#!/usr/bin/env python3
"""Add English to Zwiesprache's books: translations written by you, or by an AI assistant working in this folder.

  python3 tools/translations.py list
  python3 tools/translations.py status <book>
  python3 tools/translations.py export <book> [--chapter N|N-M] [--all] [-o FILE]
  python3 tools/translations.py import <book> FILE [--model NAME] [--replace]

<book> is a book id or part of its title ("effi briest").

export writes one JSON object per line for each paragraph that has no English yet
(every paragraph with --all):
  {"ch": 3, "i": 12, "k": "p", "de": "German paragraph"}
Write the English in the same shape and import it:
  {"ch": 3, "i": 12, "en": "English paragraph"}
A "de" kept in a line is compared with the book, so a misaligned file stops before anything
is written. Paragraphs that already have English are kept unless --replace is given.
The reader shows new English the next time the book is opened.

Only the Python standard library is used. The data folder is
~/Library/Application Support/Zwiesprache (or $ZW_DATA).
"""
import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

DATA = Path(os.environ.get("ZW_DATA") or Path.home() / "Library" / "Application Support" / "Zwiesprache")
BOOKS = DATA / "books"
DB_PATH = DATA / "library.db"


def connect():
    if not DB_PATH.exists():
        sys.exit(f"No library at {DB_PATH}")
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    return c


def find_book(db, ref):
    rows = db.execute("SELECT id, title, author FROM books ORDER BY title").fetchall()
    hits = [r for r in rows if r["id"] == ref] or [r for r in rows if ref.lower() in (r["title"] or "").lower()]
    if len(hits) != 1:
        names = "\n  ".join(f'{r["id"]}  {r["title"]}' for r in (hits or rows))
        sys.exit(f'{"No" if not hits else "More than one"} book matches "{ref}":\n  {names}')
    return hits[0]


def chapters(book_id):
    return json.loads((BOOKS / book_id / "book.json").read_text())["chapters"]


def have(db, book_id):
    return {(r["chapter"], r["para"]): r["model"]
            for r in db.execute("SELECT chapter, para, model FROM translations WHERE book_id=?", (book_id,))}


def text_paras(chs):
    for n, c in enumerate(chs):
        for i, p in enumerate(c["paras"]):
            if p.get("k") != "s":
                yield n, i, p


def chapter_range(spec, count):
    if not spec:
        return range(count)
    a, _, b = spec.partition("-")
    a, b = int(a), int(b or a)
    if not (0 <= a <= b < count):
        sys.exit(f"Chapters run from 0 to {count - 1}")
    return range(a, b + 1)


def cmd_list(db, _):
    for r in db.execute("SELECT id, title FROM books ORDER BY title"):
        chs = chapters(r["id"])
        total = sum(1 for _ in text_paras(chs))
        done = len(have(db, r["id"]))
        print(f'{r["id"]}  {done:>5} / {total:<5} {100 * done // max(total, 1):>3} %  {r["title"]}')


def cmd_status(db, a):
    b = find_book(db, a.book)
    chs, got = chapters(b["id"]), have(db, b["id"])
    print(f'{b["title"]} ({b["id"]})')
    for n, c in enumerate(chs):
        ids = [(n, i) for i, p in enumerate(c["paras"]) if p.get("k") != "s"]
        done = sum(1 for k in ids if k in got)
        print(f'  ch {n:>3}  {done:>4} / {len(ids):<4}  {c["title"][:60]}')
    models = {}
    for m in got.values():
        models[m] = models.get(m, 0) + 1
    print("  by: " + (", ".join(f"{m} {k}" for m, k in sorted(models.items(), key=lambda x: -x[1])) or "nobody yet"))


def cmd_export(db, a):
    b = find_book(db, a.book)
    chs, got = chapters(b["id"]), have(db, b["id"])
    want = set(chapter_range(a.chapter, len(chs)))
    out = open(a.output, "w", encoding="utf-8") if a.output else sys.stdout
    n = 0
    for ch, i, p in text_paras(chs):
        if ch in want and (a.all or (ch, i) not in got):
            out.write(json.dumps({"ch": ch, "i": i, "k": p.get("k", "p"), "de": p["t"]}, ensure_ascii=False) + "\n")
            n += 1
    if a.output:
        out.close()
    print(f'{n} paragraphs of "{b["title"]}" exported', file=sys.stderr)


def cmd_import(db, a):
    b = find_book(db, a.book)
    chs = chapters(b["id"])
    rows, problems = [], []
    for ln, line in enumerate(Path(a.file).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
            ch, i, en = int(d["ch"]), int(d["i"]), str(d["en"]).strip()
        except Exception as e:
            problems.append(f"line {ln}: {e!r}")
            continue
        if not (0 <= ch < len(chs) and 0 <= i < len(chs[ch]["paras"])):
            problems.append(f"line {ln}: no paragraph ch {ch} / {i}")
            continue
        p = chs[ch]["paras"][i]
        if p.get("k") == "s":
            problems.append(f"line {ln}: ch {ch} / {i} is a separator")
        elif "de" in d and d["de"].strip() != p["t"].strip():
            problems.append(f"line {ln}: the German does not match ch {ch} / {i}")
        elif not en:
            problems.append(f"line {ln}: empty English")
        else:
            rows.append((b["id"], ch, i, a.model, en, time.time()))
    if problems:
        sys.exit("Nothing imported:\n  " + "\n  ".join(problems[:30]))
    verb = "INSERT OR REPLACE" if a.replace else "INSERT OR IGNORE"
    with db:
        before = db.total_changes
        db.executemany(f"{verb} INTO translations(book_id, chapter, para, model, text, created) VALUES(?,?,?,?,?,?)", rows)
        added = db.total_changes - before
    print(f'{added} translations added to "{b["title"]}"'
          + (f", {len(rows) - added} kept as they were (use --replace to overwrite)" if len(rows) > added else ""))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    s = sub.add_parser("status"); s.add_argument("book")
    e = sub.add_parser("export"); e.add_argument("book"); e.add_argument("--chapter"); e.add_argument("--all", action="store_true")
    e.add_argument("-o", "--output")
    i = sub.add_parser("import"); i.add_argument("book"); i.add_argument("file")
    i.add_argument("--model", default="claude"); i.add_argument("--replace", action="store_true")
    a = ap.parse_args()
    db = connect()
    {"list": cmd_list, "status": cmd_status, "export": cmd_export, "import": cmd_import}[a.cmd](db, a)


if __name__ == "__main__":
    main()
