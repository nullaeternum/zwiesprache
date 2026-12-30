"""A daily backup of the library: every translation, saved word, bookmark and setting, and the text of
each book. The original EPUB/PDF files, covers and spoken audio are not included.

To restore one: quit Zwiesprache, unzip the file, and copy library.db and books/ back into
~/Library/Application Support/Zwiesprache (deleting library.db-wal and library.db-shm there first)."""
import os
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

from .paths import BOOKS, DB_PATH, SUPPORT

FOLDER = SUPPORT / "backups"
KEEP = 14


def daily(now=None):
    """Make today's backup unless there is one, and keep the newest fourteen. Returns the new file, or None."""
    FOLDER.mkdir(exist_ok=True)
    dest = FOLDER / f"library-{time.strftime('%Y-%m-%d', time.localtime(now))}.zip"
    if dest.exists():
        return None
    with tempfile.TemporaryDirectory(dir=FOLDER) as tmp:
        copy, part = Path(tmp) / "library.db", Path(tmp) / "part.zip"
        src, dst = sqlite3.connect(DB_PATH), sqlite3.connect(copy)
        try:
            src.backup(dst)                      # consistent even while the app is writing
        finally:
            src.close()
            dst.close()
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(copy, "library.db")
            for f in sorted(BOOKS.glob("*/book.json")):
                z.write(f, f"books/{f.parent.name}/book.json")
        part.chmod(0o600)
        os.replace(part, dest)                   # only a finished backup ever gets the real name
    for old in sorted(FOLDER.glob("library-*.zip"))[:-KEEP]:
        old.unlink()
    return dest
