"""SQLite storage: library, reading progress, translations, saved words, settings."""
import json
import re
import sqlite3
import threading
import time

from .paths import DB_PATH

DEFAULT_SETTINGS = {
    "theme": "dark",              # dark | light
    "layout": "interleaved",      # interleaved | side
    "fontSize": 20,
    "showTranslation": True,
    "deVoice": "de-DE-KatjaNeural",
    "enVoice": "en-GB-RyanNeural",
    "deRate": 0,                  # percent, -50 .. +100
    "enRate": 0,
    "order": "de-en",             # de-en | en-de | de | en
    "pauseLang": 450,             # ms between the two languages
    "pausePara": 900,             # ms between paragraphs
    "readHeadings": True,
    "wordHighlight": True,
    "resumeOnLaunch": True,
    "knownLevel": 3000,           # the N most common words count as known (your level)
    "markRare": True,             # underline words you may not know
    "highlightWords": True,       # highlight the spoken word inside the lit sentence
    "phoneAccess": False,         # let a paired iPhone or iPad on the same Wi-Fi use the reader
    "phoneToken": "",
    "phoneAway": False,           # also let it in through Tailscale, away from home
    "aiWords": False,             # pressing a German word explains it (explain.py) instead of just saving it
    "aiProvider": "off",          # who translates the page being read: off | ollama | claude | openai
    "aiOllamaUrl": "http://127.0.0.1:11434",
    "aiOllamaModel": "translategemma:4b",
    "aiOllamaWordModel": "gemma3:4b",
    "aiClaudeModel": "claude-opus-5-6",
    "aiOpenaiModel": "gpt-6.3-astra",      # API keys are not settings: see translator.py
}
CHOICES = {"theme": ("dark", "light"), "layout": ("interleaved", "side"), "order": ("de-en", "en-de", "de", "en"),
           "aiProvider": ("off", "ollama", "claude", "openai")}
RANGES = {"fontSize": (15, 30), "deRate": (-50, 100), "enRate": (-50, 100), "pauseLang": (0, 2000),
          "pausePara": (0, 3000), "knownLevel": (0, 50000)}


def valid_setting(key, value):
    if key not in DEFAULT_SETTINGS or type(value) is not type(DEFAULT_SETTINGS[key]):
        return False
    if key in CHOICES:
        return value in CHOICES[key]
    if key in RANGES:
        return RANGES[key][0] <= value <= RANGES[key][1]
    if key == "aiOllamaUrl" and not re.fullmatch(r"https?://[^\s/?#@]+/?", value):
        return False
    return not isinstance(value, str) or len(value) <= 100


SCHEMA = """
CREATE TABLE IF NOT EXISTS books(
  id TEXT PRIMARY KEY, title TEXT, author TEXT, format TEXT, lang TEXT,
  added REAL, last_opened REAL, n_chapters INTEGER, n_paras INTEGER,
  has_cover INTEGER DEFAULT 0, source_name TEXT
);
CREATE TABLE IF NOT EXISTS progress(
  book_id TEXT PRIMARY KEY, chapter INTEGER, para INTEGER, percent REAL, updated REAL
);
CREATE TABLE IF NOT EXISTS translations(
  book_id TEXT, chapter INTEGER, para INTEGER, model TEXT, text TEXT, created REAL,
  PRIMARY KEY(book_id, chapter, para)
);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS bookmarks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, book_id TEXT, chapter INTEGER, para INTEGER, note TEXT, snippet TEXT, created REAL
);
CREATE TABLE IF NOT EXISTS known(lemma TEXT, lang TEXT, added REAL, PRIMARY KEY(lemma, lang));
CREATE TABLE IF NOT EXISTS words(
  id INTEGER PRIMARY KEY AUTOINCREMENT, word TEXT, lemma TEXT, lang TEXT,
  sentence TEXT, sentence_tr TEXT, book_id TEXT, book_title TEXT, chapter INTEGER, para INTEGER,
  added REAL, due REAL, interval REAL DEFAULT 0, ease REAL DEFAULT 2.5, reps INTEGER DEFAULT 0,
  lapses INTEGER DEFAULT 0, UNIQUE(lemma, lang)
);
CREATE TABLE IF NOT EXISTS word_notes(
  word TEXT, sentence TEXT, model TEXT, data TEXT, created REAL, PRIMARY KEY(word, sentence)
);
"""


class DB:
    def __init__(self, path=DB_PATH):
        self.c = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.c.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.c.execute("PRAGMA journal_mode=WAL")
            self.c.execute("PRAGMA synchronous=NORMAL")
            self.c.executescript(SCHEMA)
            # clear what early versions left behind (they explained words)
            self.c.execute("DROP TABLE IF EXISTS lookups")
            self.c.execute(f"DELETE FROM settings WHERE key NOT IN ({','.join('?' * len(DEFAULT_SETTINGS))})",
                           tuple(DEFAULT_SETTINGS))

    def q(self, sql, args=()):
        with self.lock:
            return self.c.execute(sql, args).fetchall()

    def x(self, sql, args=()):
        with self.lock:
            self.c.execute(sql, args)

    # ---- books -------------------------------------------------------------
    def books(self):
        rows = self.q("""SELECT b.*, p.chapter, p.para, p.percent, p.updated
                         FROM books b LEFT JOIN progress p ON p.book_id=b.id
                         ORDER BY COALESCE(b.last_opened, b.added) DESC""")
        return [dict(r) for r in rows]

    def book(self, book_id):
        r = self.q("SELECT * FROM books WHERE id=?", (book_id,))
        return dict(r[0]) if r else None

    def add_book(self, m):
        self.x("""INSERT OR REPLACE INTO books(id,title,author,format,lang,added,last_opened,n_chapters,n_paras,has_cover,source_name)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
               (m["id"], m["title"], m.get("author"), m["format"], m.get("lang"), time.time(), None,
                m["n_chapters"], m["n_paras"], 1 if m.get("has_cover") else 0, m.get("source_name")))

    def delete_book(self, book_id):
        with self.lock:
            for t, col in (("books", "id"), ("progress", "book_id"), ("translations", "book_id"), ("bookmarks", "book_id")):
                self.c.execute(f"DELETE FROM {t} WHERE {col}=?", (book_id,))

    def touch_book(self, book_id):
        self.x("UPDATE books SET last_opened=? WHERE id=?", (time.time(), book_id))

    def last_book(self):
        r = self.q("SELECT id FROM books WHERE last_opened IS NOT NULL ORDER BY last_opened DESC LIMIT 1")
        return r[0]["id"] if r else None

    # ---- progress ------------------------------------------------------------
    def progress(self, book_id):
        r = self.q("SELECT chapter, para, percent FROM progress WHERE book_id=?", (book_id,))
        return dict(r[0]) if r else {"chapter": 0, "para": 0, "percent": 0.0}

    def set_progress(self, book_id, chapter, para, percent):
        self.x("""INSERT INTO progress(book_id,chapter,para,percent,updated) VALUES(?,?,?,?,?)
                  ON CONFLICT(book_id) DO UPDATE SET chapter=excluded.chapter, para=excluded.para,
                  percent=excluded.percent, updated=excluded.updated""",
               (book_id, chapter, para, percent, time.time()))

    # ---- translations ---------------------------------------------------------
    def translations_for(self, book_id, chapter):
        rows = self.q("SELECT para, text FROM translations WHERE book_id=? AND chapter=?", (book_id, chapter))
        return {r["para"]: r["text"] for r in rows}

    def translation(self, book_id, chapter, para):
        r = self.q("SELECT text FROM translations WHERE book_id=? AND chapter=? AND para=?", (book_id, chapter, para))
        return r[0]["text"] if r else None

    def add_translation(self, book_id, chapter, para, model, text):
        """Keep a new translation unless the paragraph has one -> the one it has now, or None if the book is gone."""
        self.x("""INSERT OR IGNORE INTO translations(book_id, chapter, para, model, text, created)
                  SELECT ?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM books WHERE id=?)""",
               (book_id, chapter, para, model, text, time.time(), book_id))
        return self.translation(book_id, chapter, para)

    def count_translations(self, book_id):
        return self.q("SELECT COUNT(*) n FROM translations WHERE book_id=?", (book_id,))[0]["n"]

    # ---- explanations of German words, each in its sentence --------------------------
    def word_note(self, word, sentence):
        r = self.q("SELECT model, data FROM word_notes WHERE word=? AND sentence=?", (word, sentence))
        return (json.loads(r[0]["data"]), r[0]["model"]) if r else None

    def save_word_note(self, word, sentence, model, note):
        self.x("INSERT OR REPLACE INTO word_notes VALUES(?,?,?,?,?)",
               (word, sentence, model, json.dumps(note, ensure_ascii=False), time.time()))

    # ---- saved words ----------------------------------------------------------------
    @staticmethod
    def _word(r):
        d = dict(r)
        d["note"] = json.loads(d["note"]) if d.get("note") else None
        d.pop("data", None)                  # libraries from before December 2026 have a column for definitions
        return d

    def words(self, query=None, due_only=False):
        sql, args = ("SELECT words.*, (SELECT n.data FROM word_notes n WHERE words.lang='de' AND n.word=words.word"
                     " AND n.sentence=words.sentence) AS note FROM words"), []
        conds = []
        if query:
            conds.append("(word LIKE ? OR sentence LIKE ? OR sentence_tr LIKE ?)")
            args += [f"%{query}%"] * 3
        if due_only:
            conds.append("due <= ?")
            args.append(time.time())
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY due ASC" if due_only else " ORDER BY added DESC"
        return [self._word(r) for r in self.q(sql, args)]

    def word(self, wid):
        r = self.q("SELECT * FROM words WHERE id=?", (wid,))
        return self._word(r[0]) if r else None

    def add_word(self, w):
        """Save a word as it stands in the book. A word saved before is left as it is -> (id, existed)."""
        now = time.time()
        with self.lock:
            old = self.q("SELECT id FROM words WHERE lemma=? AND lang=?", (w["word"], w["lang"]))
            if old:
                return old[0]["id"], True
            cur = self.c.execute(
                "INSERT INTO words(word,lemma,lang,sentence,sentence_tr,book_id,book_title,chapter,para,added,due)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (w["word"], w["word"], w["lang"], w.get("sentence"), w.get("sentence_tr"), w.get("book_id"),
                 w.get("book_title"), w.get("chapter"), w.get("para"), now, now))
            return cur.lastrowid, False

    def delete_word(self, wid):
        self.x("DELETE FROM words WHERE id=?", (wid,))

    def update_schedule(self, wid, f):
        self.x("UPDATE words SET reps=?, ease=?, interval=?, lapses=?, due=? WHERE id=?",
               (f["reps"], f["ease"], f["interval"], f["lapses"], f["due"], wid))

    def word_stats(self):
        r = self.q("SELECT COUNT(*) n, SUM(CASE WHEN due <= ? THEN 1 ELSE 0 END) due FROM words", (time.time(),))[0]
        return {"total": r["n"] or 0, "due": r["due"] or 0}

    # ---- bookmarks ------------------------------------------------------------
    def bookmarks(self, book_id):
        rows = self.q("SELECT * FROM bookmarks WHERE book_id=? ORDER BY chapter, para", (book_id,))
        return [dict(r) for r in rows]

    def add_bookmark(self, book_id, chapter, para, note, snippet):
        with self.lock:
            cur = self.c.execute("INSERT INTO bookmarks(book_id,chapter,para,note,snippet,created) VALUES(?,?,?,?,?,?)",
                                 (book_id, chapter, para, note, snippet, time.time()))
            return cur.lastrowid

    def update_bookmark(self, bid, note):
        self.x("UPDATE bookmarks SET note=? WHERE id=?", (note, bid))

    def delete_bookmark(self, bid):
        self.x("DELETE FROM bookmarks WHERE id=?", (bid,))

    # ---- words I know -----------------------------------------------------------
    def known(self, lang="de"):
        return {r["lemma"].lower() for r in self.q("SELECT lemma FROM known WHERE lang=?", (lang,))}

    def set_known(self, lemma, lang, on):
        if on:
            self.x("INSERT OR REPLACE INTO known VALUES(?,?,?)", (lemma, lang, time.time()))
        else:
            self.x("DELETE FROM known WHERE lemma=? COLLATE NOCASE AND lang=?", (lemma, lang))

    # ---- settings -------------------------------------------------------------
    def settings(self):
        s = dict(DEFAULT_SETTINGS)
        for r in self.q("SELECT key, value FROM settings"):
            try:
                v = json.loads(r["value"])
            except ValueError:
                continue
            if valid_setting(r["key"], v):
                s[r["key"]] = v
        return s

    def update_settings(self, changes: dict):
        with self.lock:
            for k, v in changes.items():
                if valid_setting(k, v):
                    self.c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, json.dumps(v)))
        return self.settings()
