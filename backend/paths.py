"""Where Zwiesprache keeps its things."""
import os
from pathlib import Path

APP_NAME = "Zwiesprache"
HERE = Path(__file__).resolve().parent

SUPPORT = Path(os.environ.get("ZW_DATA") or (Path.home() / "Library" / "Application Support" / APP_NAME))
BOOKS = SUPPORT / "books"
AUDIO = SUPPORT / "audio"
LOGS = SUPPORT / "logs"
DB_PATH = SUPPORT / "library.db"

WEB = Path(os.environ.get("ZW_WEB") or (HERE.parent / "web"))
OCR_BIN = Path(os.environ.get("ZW_OCR") or (HERE.parent / "bin" / "zw-ocr"))

for _p in (BOOKS, AUDIO, LOGS):
    _p.mkdir(parents=True, exist_ok=True)
