"""Turn EPUB and PDF files into a list of chapters, each a list of paragraphs.

Book structure produced:
    {"title", "author", "lang", "format",
     "chapters": [{"title": str, "paras": [{"k": "h"|"p"|"s", "t": str, "pg": int?}]}]}
k = h (heading), p (paragraph), s (scene separator; not read or translated)
optional: c = 1 (continuation part of a split paragraph), f = "verse" (keeps its line breaks, set flush left)
or "sign" (a notice, door name or placard, centred as in print)
"""
import json
import posixpath
import re
import sqlite3
import statistics
import subprocess
import zipfile
from collections import Counter
from functools import lru_cache
from html.entities import html5
from pathlib import Path
from urllib.parse import unquote

from lxml import etree
from lxml import html as lhtml

MAX_PARA = 600           # longer paragraphs are split at sentence ends into parts read one by one
LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"}
SEP_RE = re.compile(r"^[\s\*·•∙⁂❦❧☙✠†~—–\-_=#.]+$")
TERMINAL = tuple('.!?:;…"»«”“’\')]')
BR = " "


class ImportError_(Exception):
    pass


# --------------------------------------------------------------------------- utils
def clean_text(s: str) -> str:
    for a, b in LIGATURES.items():
        s = s.replace(a, b)
    s = s.replace("­", "").replace(" ", " ").replace("​", "")
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in s.split(BR)]
    lines = [ln for ln in lines if ln]
    return "\n".join(lines)


def split_long(text: str, limit=MAX_PARA):
    """Split a long paragraph into parts of about 350-600 characters at sentence ends."""
    if len(text) <= limit:
        return [text]
    sents, last = [], 0
    for m in re.finditer(r"[.!?…;:][»«“”\"')\]]*\s+(?=[»„“\"'(\[A-ZÄÖÜ0-9–—])", text):
        sents.append(text[last:m.end()].strip())
        last = m.end()
    sents.append(text[last:].strip())
    sents = [x for x in sents if x]
    target = limit * 0.8
    out, cur = [], ""
    for s in sents:
        if cur and len(cur) + len(s) + 1 > target:
            out.append(cur)
            cur = s
        else:
            cur = (cur + " " + s).strip()
    if cur:
        if out and len(cur) < 140:
            out[-1] = out[-1] + " " + cur
        else:
            out.append(cur)
    return out


def make_para(kind, text, **extra):
    text = clean_text(text)
    if not text:
        return []
    if kind != "h" and SEP_RE.match(text) and len(text) < 40:
        return [{"k": "s", "t": "❦"}]
    if kind == "h":
        return [{"k": "h", "t": text, **extra}]
    parts = split_long(text)
    return [{"k": "p", "t": t, **({"c": 1} if j else {}), **extra} for j, t in enumerate(parts)]


BOILER_RE = re.compile(r"^(produced by|with the assistance of|e-?text prepared by|transcriber'?s? note|this ebook was produced)", re.I)


def finish(book):
    # a chapter holding only headings ("Erster Teil") is merged into the next one
    merged, carry = [], None
    for ch in book["chapters"]:
        paras = [p for p in ch["paras"] if p["t"].strip() and not BOILER_RE.match(p["t"])]
        if carry:
            paras = carry["paras"] + paras
            carry = None
        if paras and all(p["k"] in ("h", "s") for p in paras) and len(paras) <= 3:
            carry = {"title": ch.get("title"), "paras": paras, "page_sections": ch.get("page_sections")}
            continue
        merged.append({"title": ch.get("title"), "paras": paras, "page_sections": ch.get("page_sections")})
    if carry:
        merged.append(carry)
    book["chapters"] = merged
    chapters = []
    for ch in book["chapters"]:
        paras = ch["paras"]
        # drop leading / trailing separators
        while paras and paras[0]["k"] == "s":
            paras.pop(0)
        while paras and paras[-1]["k"] == "s":
            paras.pop()
        if not paras:
            continue
        title = (ch.get("title") or "").strip()
        if not title:
            h = next((p["t"] for p in paras if p["k"] == "h"), None)
            title = h or (paras[0]["t"][:40] + "…")
        sections = [{"title": p["t"][:100], "para": i} for i, p in enumerate(paras)
                    if i > 0 and p["k"] == "h" and p.get("lvl") != 1 and len(p["t"]) <= 100]
        if not sections and ch.get("page_sections"):
            sections = _page_sections(paras)
        for p in paras:
            p.pop("fn", None)
        ch = {"title": title[:120], "paras": paras}
        if 0 < len(sections) <= 200:
            ch["sections"] = sections
        chapters.append(ch)
    if not chapters:
        raise ImportError_("No readable text found in this book.")
    book["chapters"] = chapters
    return book


# --------------------------------------------------------------------------- EPUB
NS = {
    "c": "urn:oasis:names:tc:opendocument:xmlns:container",
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
    "ncx": "http://www.daisy.org/z3986/2005/ncx/",
}
BLOCK = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "pre", "dd", "dt",
         "section", "article", "header", "footer", "aside", "figure", "figcaption", "table", "tr",
         "td", "th", "ul", "ol", "dl", "hr", "main", "body", "center", "address", "tbody", "thead",
         "caption", "hgroup", "details", "summary", "nav"}
HEADS = {"h1", "h2", "h3", "h4", "h5", "h6"}
SKIP_TAGS = {"script", "style", "head", "title", "svg", "math", "rt", "rp", "noscript", "template", "img",
             "audio", "video", "object", "iframe"}
SKIP_CLASS = re.compile(r"\b(pagenum|pageno|page-?num|pg-boilerplate|footnote-?ref|noteref|linenum)\b", re.I)
SKIP_ID = re.compile(r"^(pg-header|pg-footer)", re.I)
XML_PARSER = etree.XMLParser(recover=True, resolve_entities=False, no_network=True, huge_tree=True)


def _local(el):
    t = el.tag
    if not isinstance(t, str):
        return None
    return etree.QName(t).localname.lower() if t.startswith("{") else t.lower().split(":")[-1]


def _xml(data: bytes):
    """Parse XML after turning HTML's named letters (&uuml;) into numbers (&#252;): XML knows only
    five names, and the parser drops all others together with the letter."""
    def number(m):
        name = m.group(1).decode()
        chars = None if name in ("amp", "lt", "gt", "quot", "apos") else html5.get(name + ";")
        return "".join(f"&#{ord(c)};" for c in chars).encode() if chars else m.group(0)
    return etree.fromstring(re.sub(rb"&([A-Za-z][A-Za-z0-9]*);", number, data), XML_PARSER)


def _parse_xhtml(data: bytes):
    root = None
    try:
        root = _xml(data)
    except Exception:
        root = None
    if root is None or len(root) == 0:
        try:
            root = lhtml.fromstring(data)
        except Exception:
            return None
    return root


def _toc_from_nav(z, href):
    try:
        root = _parse_xhtml(z.read(href))
    except Exception:
        return []
    if root is None:
        return []
    base = posixpath.dirname(href)
    navs = [n for n in root.iter() if _local(n) == "nav"]
    toc_nav = None
    for n in navs:
        typ = " ".join(v for k, v in n.attrib.items() if k.endswith("type"))
        if "toc" in typ:
            toc_nav = n
            break
    if toc_nav is None and navs:
        toc_nav = navs[0]
    if toc_nav is None:
        return []
    out = []

    def walk_ol(ol, depth):
        for li in ol:
            if _local(li) != "li":
                continue
            a = next((c for c in li if _local(c) in ("a", "span")), None)
            if a is not None:
                label = clean_text("".join(a.itertext()))
                href_ = a.get("href")
                if href_:
                    out.append((depth, label, posixpath.normpath(posixpath.join(base, unquote(href_)))))
            for c in li:
                if _local(c) == "ol":
                    walk_ol(c, depth + 1)

    for c in toc_nav.iter():
        if _local(c) == "ol":
            walk_ol(c, 1)
            break
    return out


def _toc_from_ncx(z, href):
    try:
        root = _xml(z.read(href))
    except Exception:
        return []
    if root is None:
        return []
    base = posixpath.dirname(href)
    out = []

    def walk(node, depth):
        for np_ in node:
            if _local(np_) != "navpoint":
                continue
            label = ""
            src = None
            for c in np_:
                if _local(c) == "navlabel":
                    label = clean_text("".join(c.itertext()))
                elif _local(c) == "content":
                    src = c.get("src")
            if src:
                out.append((depth, label, posixpath.normpath(posixpath.join(base, unquote(src)))))
            walk(np_, depth + 1)

    navmap = next((n for n in root.iter() if _local(n) == "navmap"), None)
    if navmap is not None:
        walk(navmap, 1)
    return out


def _choose_toc_level(toc):
    """Flatten the TOC (up to 3 levels deep); heading-only chapters get merged later."""
    return [t for t in toc if t[0] <= 3]


def parse_epub(path: Path, stem=None):
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise ImportError_("This EPUB file is damaged (not a valid zip archive).")
    names = set(z.namelist())
    try:
        cont = _xml(z.read("META-INF/container.xml"))
        opf_path = cont.find(".//c:rootfile", NS).get("full-path")
    except Exception:
        opf_path = next((n for n in names if n.endswith(".opf")), None)
    if not opf_path:
        raise ImportError_("Could not find the book's content list (OPF).")
    opf = _xml(z.read(opf_path))
    base = posixpath.dirname(opf_path)

    def md(tag):
        el = opf.find(f".//dc:{tag}", NS)
        return clean_text(el.text) if el is not None and el.text else None

    title, author, lang = md("title"), md("creator"), (md("language") or "")[:2].lower()

    manifest = {}
    cover_id = None
    for it in opf.iter():
        ln = _local(it)
        if ln == "item":
            href = posixpath.normpath(posixpath.join(base, unquote(it.get("href", ""))))
            manifest[it.get("id")] = (href, it.get("media-type", ""), it.get("properties", "") or "")
        elif ln == "meta" and it.get("name") == "cover":
            cover_id = it.get("content")
    spine_el = next((e for e in opf.iter() if _local(e) == "spine"), None)
    spine = []
    if spine_el is not None:
        for ir in spine_el:
            if _local(ir) == "itemref" and ir.get("idref") in manifest:
                href, mt, _ = manifest[ir.get("idref")]
                if "html" in mt or href.endswith((".xhtml", ".html", ".htm")):
                    spine.append(href)

    # table of contents
    toc = []
    nav = next((v[0] for v in manifest.values() if "nav" in v[2].split()), None)
    if nav and nav in names:
        toc = _toc_from_nav(z, nav)
    if not toc:
        ncx_id = spine_el.get("toc") if spine_el is not None else None
        ncx = manifest.get(ncx_id, (None,))[0] if ncx_id else None
        ncx = ncx or next((v[0] for v in manifest.values() if v[1] == "application/x-dtbncx+xml"), None)
        if ncx and ncx in names:
            toc = _toc_from_ncx(z, ncx)
    toc = [t for t in _choose_toc_level(toc) if not SKIP_ID.match(t[2].partition("#")[2] or "")]

    file_starts = {}     # file -> toc title (entry without fragment)
    anchors = {}         # (file, id) -> toc title
    for _, label, target in toc:
        f, _, frag = target.partition("#")
        if frag:
            anchors.setdefault((f, frag), label)
        else:
            file_starts.setdefault(f, label)

    chapters = []
    state = {"pending": None, "kind": "p", "buf": [], "cur": None, "file": None, "any_toc_hit": False}

    def start_chapter(title):
        state["cur"] = {"title": title, "paras": []}
        chapters.append(state["cur"])

    def flush():
        text = "".join(state["buf"])
        state["buf"].clear()
        paras = make_para(state["kind"], text)
        if not paras:
            return
        if state["pending"] is not None:
            start_chapter(state["pending"])
            state["pending"] = None
        if state["cur"] is None:
            start_chapter("")
        state["cur"]["paras"].extend(paras)

    def check_anchor(el):
        i = el.get("id") or el.get("name")
        if i and (state["file"], i) in anchors:
            state["pending"] = anchors[(state["file"], i)]
            state["any_toc_hit"] = True

    def walk(el):
        tag = _local(el)
        if tag is None:
            return
        cls = el.get("class") or ""
        if tag in SKIP_TAGS or SKIP_CLASS.search(cls) or SKIP_ID.match(el.get("id") or ""):
            return
        if tag == "br":
            state["buf"].append(BR)
            return
        if tag == "sup" and re.fullmatch(r"\s*[\d*†‡\[\]]+\s*", "".join(el.itertext()) or ""):
            return
        is_block = tag in BLOCK
        if is_block:
            flush()
            if tag == "hr":
                check_anchor(el)
                state["buf"].append("* * *")
                flush()
                return
        check_anchor(el)
        prev_kind = state["kind"]
        if is_block:
            state["kind"] = "h" if tag in HEADS else ("p" if prev_kind != "h" else "h")
        if el.text:
            state["buf"].append(el.text)
        for c in el:
            walk(c)
            if c.tail:
                state["buf"].append(c.tail)
        if is_block:
            flush()
            state["kind"] = prev_kind

    for f in spine:
        if f not in names:
            continue
        state["file"] = f
        if f in file_starts:
            flush()
            state["pending"] = file_starts[f]
            state["any_toc_hit"] = True
        elif not toc:
            flush()
            state["pending"] = ""      # no TOC: one chapter per spine file
        root = _parse_xhtml(z.read(f))
        if root is None:
            continue
        body = next((e for e in root.iter() if _local(e) == "body"), root)
        walk(body)
        flush()

    big = max((len(c["paras"]) for c in chapters), default=0)
    total = sum(len(c["paras"]) for c in chapters)
    if len(chapters) < 2 or (big > 150 and big > total * 0.8):
        flat = [p for c in chapters for p in c["paras"]]
        for p in flat:          # short "Erstes Kapitel" / "II." lines act as headings
            if p["k"] == "p" and len(p["t"]) < 40 and CHAPTER_RE.match(p["t"]):
                p["k"] = "h"
        resplit = _chapters_from_headings(flat, 10 ** 6)
        if resplit and len(resplit) >= 2:
            chapters = resplit

    book = {"title": title or stem or path.stem, "author": author, "lang": lang or "de", "format": "epub",
            "chapters": chapters}

    # cover image
    cover = None
    cands = [manifest[cover_id][0]] if cover_id in manifest else []
    cands += [v[0] for v in manifest.values() if "cover-image" in v[2]]
    cands += [v[0] for v in manifest.values() if v[1].startswith("image/") and "cover" in v[0].lower()]
    for c in cands:
        if c in names:
            cover = (z.read(c), Path(c).suffix.lower() or ".jpg")
            break
    return finish(book), cover


# --------------------------------------------------------------------------- PDF
class Line:
    __slots__ = ("t", "x0", "y0", "x1", "y1", "size", "bold", "page", "pw", "ph", "font")

    def __init__(self, t, x0, y0, x1, y1, size, bold, page, pw, ph, font=None):
        self.t, self.x0, self.y0, self.x1, self.y1 = t, x0, y0, x1, y1
        self.size, self.bold, self.page, self.pw, self.ph = size, bold, page, pw, ph
        self.font = font


def _pdf_text_lines(page, pno):
    import pymupdf
    d = page.get_text("dict", flags=pymupdf.TEXT_MEDIABOX_CLIP)
    pw, ph = page.rect.width, page.rect.height
    out = []
    for b in d.get("blocks", []):
        if b.get("type") != 0:
            continue
        for ln in b.get("lines", []):
            dx, dy = ln.get("dir", (1, 0))
            if abs(dy) > 0.2:
                continue      # vertical / rotated text (spines, margins)
            spans = [s for s in ln.get("spans", []) if s.get("text")]
            text = "".join(s["text"] for s in spans)
            if not text.strip():
                continue
            weights = [(len(s["text"].strip()), s["size"], s.get("flags", 0)) for s in spans]
            tot = sum(w for w, _, _ in weights) or 1
            size = sum(w * sz for w, sz, _ in weights) / tot
            bold = sum(w for w, _, fl in weights if fl & 16) > tot / 2
            fonts = Counter()
            for sp in spans:
                fonts[sp.get("font") or ""] += len(sp["text"].strip())
            x0, y0, x1, y1 = ln["bbox"]
            out.append(Line(text, x0, y0, x1, y1, size, bold, pno, pw, ph, fonts.most_common(1)[0][0] or None))
    return out


def _ocr_pages(path, ocr_bin, progress, n_pages):
    """Run the Vision helper over the whole PDF; returns the per-page messages."""
    if not Path(ocr_bin).exists():
        raise ImportError_("This PDF needs text recognition, and the OCR helper is missing.")
    proc = subprocess.Popen([str(ocr_bin), str(path), "de-DE,en-US"], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, bufsize=1)
    pages, code = [], None
    try:
        for raw in proc.stdout:
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if "error" in msg:
                raise ImportError_("Text recognition failed: " + msg["error"])
            if "page" not in msg:
                continue
            pages.append(msg)
            progress(0.05 + 0.85 * len(pages) / max(1, n_pages),
                     f"Recognising text: page {len(pages)} of {n_pages}")
        code = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
    if code != 0 or len(pages) < n_pages:
        raise ImportError_(f"Text recognition stopped early (page {len(pages)} of {n_pages}).")
    pages.sort(key=lambda m: m["page"])
    return pages


_FREQ = None


def _word_score(text):
    """Share of words that are real German or English words (OCR junk scores low)."""
    global _FREQ
    if _FREQ is None:
        from .lexicon import Frequency
        f = Frequency()
        _FREQ = (f._load("de"), f._load("en"))
    toks = re.findall(r"[^\W\d_]{2,}", text.lower())
    if not toks:
        return 0.0, 0
    known = sum(1 for t in toks if t in _FREQ[0] or t in _FREQ[1])
    return known / len(toks), len(toks)


def _page_lines(pg):
    """The plain lines of a recognised page."""
    return [Line(ln["t"], ln["x0"], ln["y0"], ln["x1"], ln["y1"], (ln["y1"] - ln["y0"]) * 0.82, False,
                 pg["page"], pg["w"], pg["h"]) for ln in pg.get("lines", [])]


def _letters(text):
    return sum(c.isalpha() for c in text)


def _doc_pages_to_paras(pages):
    """Paragraphs from Apple's document reader: headings get a level (1 = book/part/chapter,
    2 = section), footnotes, page numbers and illustration junk are dropped.
    Returns (paragraphs, numbers of the pages whose text was mostly left out)."""
    kept, skipped = Counter(), []          # letters kept, by page
    lhs = sorted(p["lh"] for pg in pages for p in pg.get("paras", []) if len(p["lines"]) >= 3)
    body_lh = lhs[len(lhs) // 2] if lhs else 10.0
    out = []
    for pg in pages:
        W, H = pg["w"], pg["h"]
        paras = pg.get("paras", [])
        if pg.get("mode") != "doc":        # the document reader found nothing here: plain lines were read
            for p in _lines_to_paras(_strip_headers_footers(_page_lines(pg), len(pages)))[0]:
                kept[pg["page"]] += _letters(p["t"])
                if out and out[-1]["k"] == p["k"] == "p" and not out[-1]["t"].endswith(TERMINAL):
                    out[-1]["t"] = _join(out[-1]["t"], p["t"])
                else:
                    out.append({"k": p["k"], "t": p["t"], "pg": pg["page"] + 1})
            continue
        # a page of many tiny text fragments is a picture (cover collage, emblems), not prose
        frag = [len(" ".join(p["lines"])) for p in paras]
        if frag:
            median_len = sorted(frag)[len(frag) // 2]
            long_blocks = sum(1 for p in paras if len(p["lines"]) >= 3)
            if (len(frag) >= 8 and median_len < 28) or (len(frag) >= 5 and median_len < 28 and long_blocks <= 1):
                continue
        multi = [p for p in paras if len(p["lines"]) >= 3]
        if multi:
            xs0 = sorted(p["x0"] for p in multi); xs1 = sorted(p["x1"] for p in multi)
            c0, c1 = xs0[len(xs0) // 2], xs1[len(xs1) // 2]
        else:
            c0, c1 = W * 0.12, W * 0.88
        col_w = max(1.0, c1 - c0)
        page_lhs = sorted(p["lh"] for p in multi)
        page_lh = page_lhs[len(page_lhs) // 2] if page_lhs else body_lh
        prev_y1, prev_text = 0.0, ""
        for j, p in enumerate(paras):
            text = ""
            for ln in p["lines"]:
                ln = (ln or "").strip()
                if ln:
                    text = _join(text, ln) if text else ln
            t = clean_text(text)
            t = re.sub(r"(?<![\w])[ąạ](?=[A-ZÄÖÜ])", "«", t)          # OCR reads the « quote as "ą"
            gap = p["y0"] - prev_y1
            prev_y1 = p["y1"]
            if not t:
                continue
            if re.fullmatch(r"[\d\s\-–—.]{1,7}|[ivxlcIVXLC]{1,6}", t):
                continue                                          # page numbers
            # footnotes: a note number at the start, in the lower part of the page, in smaller type
            # (or in an edition's apparatus style "word / variant …")
            if p["y0"] > H * 0.5 and re.match(r"^[\dIl]{1,2}\s+\S", t) and \
                    (p["lh"] < page_lh * 0.96 or " / " in t[:60] or "/ " in t[:40]):
                continue
            score, ntok = _word_score(t)
            lbox = p.get("lbox") or [[p["x0"], p["y0"], p["x1"]]]
            last_x0, last_x1 = lbox[-1][0], lbox[-1][2]
            centered = abs((last_x0 + last_x1) / 2 - (c0 + c1) / 2) < col_w * 0.06 and (last_x1 - last_x0) < col_w * 0.8
            # top of a page while the previous page stopped mid-sentence: same paragraph, not a heading
            continues = (j == 0 and bool(out) and out[-1]["k"] == "p" and not out[-1]["t"].endswith(TERMINAL))
            short = len(t) <= 90 and len(p["lines"]) <= 2 and not t.endswith((",", ";", "-", "–"))
            spaced = j == 0 or gap > page_lh * 1.2
            starts_well = bool(re.match(r"^[«»„\"'(]?[A-ZÄÖÜ0-9]", t))
            after_sentence = j == 0 or not prev_text or prev_text.endswith(TERMINAL)
            numeric = bool(re.match(r"^\d", t))
            toc_line = bool(re.search(r"\.\s*\.\s*\.|\s\d{1,3}$", t))      # "II. Quellen . . . . 481"
            is_chapter = bool(CHAPTER_RE.match(t)) and len(t) <= 40 and (p.get("title") or centered) \
                and (not numeric or bool(re.fullmatch(r"\d{1,3}\.?", t))) and not toc_line and not continues
            letters = len(re.sub(r"[^\w]|\d", "", t))
            is_section = short and starts_well and after_sentence and score >= 0.6 and not numeric \
                and not continues and letters >= 4 and centered and (p.get("title") or spaced) \
                and not t.startswith(("«", "»", "„", '"', "'", "‹")) and not t.endswith(":")
            if is_chapter or is_section:
                kept[pg["page"]] += letters
                out.append({"k": "h", "lvl": 1 if is_chapter else 2, "t": t, "pg": pg["page"] + 1, "_first": j == 0})
                prev_text = t + "."
                continue
            if (ntok >= 3 and score < 0.4) or (ntok < 3 and score < 0.5 and len(t) < 25):
                continue                                          # OCR junk from pictures
            kept[pg["page"]] += letters
            if continues:
                out[-1]["t"] = _join(out[-1]["t"], t)           # paragraph continues from the previous page
                prev_text = out[-1]["t"]
                continue
            out.append({"k": "p", "t": t, "pg": pg["page"] + 1, "_first": j == 0})
            prev_text = t
    # a contents page lists several books/chapters: those are not chapter starts
    per_page = Counter(p["pg"] for p in out if p["k"] == "h" and p.get("lvl") == 1)
    final = []
    for p in out:
        if p["k"] == "h" and p.get("lvl") == 1 and per_page[p["pg"]] >= 2:
            p = {**p, "k": "p", "lvl": None}
        p.pop("_first", None)
        if p.get("lvl") is None:
            p.pop("lvl", None)
        for piece in make_para(p["k"], p["t"], pg=p["pg"]):
            if p["k"] == "h" and "lvl" in p:
                piece["lvl"] = p["lvl"]
            final.append(piece)
    for pg in pages:
        read = _letters(" ".join(ln or "" for p in pg.get("paras", []) for ln in p["lines"])
                        or " ".join(ln["t"] for ln in pg.get("lines", [])))
        if read - kept[pg["page"]] >= max(80, read / 2):
            skipped.append(pg["page"] + 1)
    return final, skipped


def _chapters_from_levels(paras):
    """Level-1 headings (Erstes Buch …) make chapters; level-2 headings become their sections."""
    for lvl in (1, 2):
        heads = [i for i, p in enumerate(paras) if p["k"] == "h" and p.get("lvl") == lvl]
        if len(heads) >= 2:
            chapters = []
            if heads[0] > 0:
                chapters.append({"title": "Vorspann", "paras": paras[:heads[0]]})
            for j, i in enumerate(heads):
                end = heads[j + 1] if j + 1 < len(heads) else len(paras)
                chapters.append({"title": paras[i]["t"], "paras": paras[i:end]})
            return chapters
    return None


def _ocr_lines(path, ocr_bin, progress, n_pages):
    if not Path(ocr_bin).exists():
        raise ImportError_("This PDF is a scan without text, and the OCR helper is missing.")
    proc = subprocess.Popen([str(ocr_bin), str(path), "de-DE,en-US"], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, bufsize=1)
    out, pages = [], 0
    try:
        for raw in proc.stdout:
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if "error" in msg:
                raise ImportError_("Text recognition failed: " + msg["error"])
            if "page" not in msg:
                continue
            p, pw, ph = msg["page"], msg["w"], msg["h"]
            pages += 1
            for ln in msg["lines"]:
                h = ln["y1"] - ln["y0"]
                out.append(Line(ln["t"], ln["x0"], ln["y0"], ln["x1"], ln["y1"], h * 0.82, False, p, pw, ph))
            progress(0.05 + 0.85 * pages / max(1, n_pages), f"Recognising text (OCR): page {pages} of {n_pages}")
        code = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
    if code != 0 or pages < n_pages:
        raise ImportError_(f"Text recognition stopped early (page {pages} of {n_pages}).")
    out.sort(key=lambda ln: ln.page)
    return out


def _strip_headers_footers(lines, n_pages):
    cand = Counter()
    keyed = []
    for ln in lines:
        edge = ln.y0 < ln.ph * 0.075 or ln.y1 > ln.ph * 0.93
        key = re.sub(r"\d+", "#", ln.t.strip().lower()) if edge else None
        keyed.append(key)
        if key:
            cand[(key)] += 1
    thresh = max(3, n_pages * 0.2)
    out = []
    for ln, key in zip(lines, keyed):
        t = ln.t.strip()
        if key is not None:
            if cand[key] >= thresh:
                continue
            if re.fullmatch(r"[-–—\s]*([0-9]{1,4}|[ivxlcdm]{1,7})[-–—\s]*", t, re.I):
                continue
        out.append(ln)
    return out


SUSPENDED_RE = re.compile(r"(und|oder|bis|sowie|als|wie|bzw\.?|beziehungsweise)\b")


def _join(a: str, b: str) -> str:
    a = a.rstrip()
    b = b.lstrip()
    if a.endswith("-") and SUSPENDED_RE.match(b):
        return a + " " + b             # "Ein- und Auszahlungen": a suspended hyphen, not a line break
    if a.endswith("-") and len(a) > 1 and a[-2].isalpha() and b[:1].isalpha():
        if b[:1].islower():
            return a[:-1] + b
        return a + b
    return a + " " + b


def _lines_to_paras(lines, exact=False):
    # exact: positions come from a real text layer, not from OCR, so even a small first-line indent counts
    indent = 0.7 if exact else 0.9
    if not lines:
        return [], 0
    sizes = Counter()
    for ln in lines:
        sizes[round(ln.size * 2) / 2] += len(ln.t)
    body = sizes.most_common(1)[0][0] or 10
    # bare numbers in body size are margin line numbers / page numbers, not text
    lines = [ln for ln in lines
             if not (re.fullmatch(r"[\d\s]{1,5}", ln.t.strip()) and ln.size < body * 1.2)]
    if not lines:
        return [], body
    # left margin / right edge per page from body lines
    by_page = {}
    for ln in lines:
        by_page.setdefault(ln.page, []).append(ln)
    geo = {}
    for p, ls in by_page.items():
        bl = [l for l in ls if abs(l.size - body) < body * 0.15] or ls
        xs0 = sorted(l.x0 for l in bl)
        xs1 = sorted(l.x1 for l in bl)
        geo[p] = (xs0[len(xs0) // 8], xs1[(len(xs1) * 7) // 8])

    paras = []
    cur = None

    def push():
        if cur and cur["t"].strip():
            paras.append(cur)

    prev = None
    for ln in lines:
        t = ln.t.strip()
        is_head = ln.size >= body * 1.25 and len(t) < 120
        new = False
        if prev is None:
            new = True
        else:
            lh = max(prev.y1 - prev.y0, body)
            left, right = geo.get(ln.page, (0, ln.pw))
            prev_t = prev.t.strip()
            prev_term = prev_t.endswith(TERMINAL)
            if is_head != (cur["k"] == "h"):
                new = True
            elif ln.page != prev.page:
                new = prev_term and not prev_t.endswith("-") and (t[:1].isupper() or t[:1] in "»„\"'–—(")
                if ln.x0 > left + body * (indent - 0.1) and prev_term:
                    new = True
            else:
                gap = ln.y0 - prev.y1
                if gap > lh * 0.65:
                    new = True
                elif gap < -lh * 2:          # jumped up: new column
                    new = prev_term
                elif ln.x0 > left + body * indent and ln.x0 - prev.x0 > body * 0.6 and prev_term:
                    new = True               # first-line indent
                elif prev.x1 < right - body * 3 and prev_term and (t[:1].isupper() or t[:1] in "»„\"'–—("):
                    new = True               # previous line ended short
        if new:
            push()
            cur = {"k": "h" if is_head else "p", "t": t, "pg": ln.page + 1, "fc": Counter()}
        else:
            cur["t"] = _join(cur["t"], t)
        if ln.font:
            cur["fc"][ln.font] += len(t)
        prev = ln
    push()
    out = []
    for p in paras:
        fn = p["fc"].most_common(1)[0][0] if p.get("fc") else None
        out.extend(make_para(p["k"], p["t"], pg=p["pg"], **({"fn": fn} if fn else {})))
    return out, body


CHAPTER_RE = re.compile(r"^(kapitel|chapter|teil|abschnitt|lektion|geschichte|buch|part|story|"
                        r"\w+(es|er|te)\s+(kapitel|teil|buch|abschnitt)\b|"
                        r"\d{1,3}\s*[\.\):]?\s|\d{1,3}$|[IVXLC]{1,7}\s*[\.\):]?(\s|$))", re.I)


def _norm(s):
    return re.sub(r"[^a-zäöüß0-9]+", "", s.lower())


def _chapters_from_toc(paras, toc, n_pages):
    lvl1 = [t for t in toc if t[0] == 1]
    entries = lvl1 if len(lvl1) >= 2 else [t for t in toc if t[0] <= 2]
    entries = sorted([(max(1, t[2]), t[1]) for t in entries if t[2] and t[2] > 0], key=lambda e: e[0])
    if len(entries) < 2:
        return None
    # paragraph index where each entry starts
    starts = []
    for page, title in entries:
        nt = _norm(title)[:24]
        idx = None
        for i, p in enumerate(paras):
            if p.get("pg", 0) < page:
                continue
            if p.get("pg", 0) > page + 1:
                break
            if nt and (_norm(p["t"])[:24] == nt or (len(nt) > 3 and _norm(p["t"]).startswith(nt[:12]))):
                idx = i
                break
        if idx is None:
            idx = next((i for i, p in enumerate(paras) if p.get("pg", 0) >= page), len(paras))
        starts.append((idx, title))
    chapters = []
    if starts and starts[0][0] > 0:
        chapters.append({"title": "Vorspann", "paras": paras[:starts[0][0]]})
    for j, (idx, title) in enumerate(starts):
        end = starts[j + 1][0] if j + 1 < len(starts) else len(paras)
        if end > idx:
            chapters.append({"title": title, "paras": paras[idx:end]})
        elif chapters and j + 1 < len(starts):
            pass
    return chapters


def _chapters_from_headings(paras, n_pages):
    heads = [i for i, p in enumerate(paras) if p["k"] == "h" and CHAPTER_RE.match(p["t"])]
    if len(heads) < 2:
        heads = [i for i, p in enumerate(paras) if p["k"] == "h"]
        if not (2 <= len(heads) <= max(3, n_pages)):
            heads = []
    if len(heads) < 2:
        return None
    chapters = []
    if heads[0] > 0:
        chapters.append({"title": "Vorspann", "paras": paras[:heads[0]]})
    for j, i in enumerate(heads):
        end = heads[j + 1] if j + 1 < len(heads) else len(paras)
        chapters.append({"title": paras[i]["t"], "paras": paras[i:end]})
    return chapters


def _chapters_by_pages(paras, n_pages, per=10):
    chapters = []
    for start in range(1, n_pages + 1, per):
        end = min(n_pages, start + per - 1)
        chunk = [p for p in paras if start <= p.get("pg", 1) <= end]
        if chunk:
            chapters.append({"title": f"Seiten {start}–{end}", "paras": chunk})
    return chapters


def _page_sections(paras, every=10, min_span=40):
    """Very long parts without headings get a section every `every` pages ("Seiten 57–66")."""
    pgs = [p["pg"] for p in paras if p.get("pg")]
    if not pgs or pgs[-1] - pgs[0] < min_span:
        return []
    out, nxt = [], pgs[0]
    for i, p in enumerate(paras):
        pg = p.get("pg")
        if pg and pg >= nxt:
            out.append({"title": f"Seiten {pg}–{min(pg + every - 1, pgs[-1])}", "para": i})
            nxt = pg + every
    return out if len(out) > 1 else []


# ---- OCR noise in old e-book text layers ------------------------------------------------
DICT_PATH = Path(__file__).resolve().parent.parent / "data" / "dict_de.sqlite"


@lru_cache(maxsize=1)
def _dict_db():
    try:
        return sqlite3.connect(f"file:{DICT_PATH}?mode=ro", uri=True, check_same_thread=False) if DICT_PATH.exists() else None
    except Exception:
        return None


@lru_cache(maxsize=2)
def _freq_rank(lang="de"):
    ranks = {}
    try:
        with open(DICT_PATH.parent / f"freq_{lang}.txt", encoding="utf-8") as f:
            for i, line in enumerate(f):
                ranks.setdefault(line.split(" ", 1)[0], i + 1)
    except Exception:
        pass
    return ranks


def _rank(w, lang="de"):
    return _freq_rank(lang).get(w.lower(), 10 ** 6)


@lru_cache(maxsize=20000)
def _is_verb_form(w):
    db = _dict_db()
    return bool(db and db.execute("select 1 from form where form in (?, ?) and pos = 'verb' limit 1", (w, w.lower())).fetchone())


@lru_cache(maxsize=50000)
def _is_word(w):
    db = _dict_db()
    if db is None:
        return True                     # no dictionary: never "repair" anything
    lw = w.lower()
    return bool(db.execute("select 1 from form where form in (?, ?) limit 1", (w, lw)).fetchone()
                or db.execute("select 1 from lemma where word in (?, ?) limit 1", (w, lw)).fetchone())


WORD_TOK = re.compile(r"[^\W\d_]+")
ANDERN_DET = r"(?:der|die|das|den|dem|des|eine|einer|einem|einen|eines|keine|keinen|keinem|keiner|alle|allen|aller|allem|im|am|zum|zur|vom|beim|mit|von|unter|vor|bei|nach|aus|für|gegen|ohne|über|jenen|diesen|meinen|seinen|ihren|unsern|tausend)"
ANDERN_AFTER_DET = re.compile(rf"\b((?i:{ANDERN_DET}))\s+'?ändern\b(?!\s+sich\b)")
ANDERN_BEFORE_NOUN = re.compile(r"\bändern(?=\s+(?!(?:Sie|Ihr|Ihre|Ihnen|Ihren|Ihrer|Ich|Er|Es|Wir|Du)\b)[A-ZÄÖÜ][a-zäöüß])")
STRAY_QUOTE = re.compile(r'(?<=[A-Za-zäöüß,] )"(?=[A-ZÄÖÜ][a-zäöüß])')
SPACE_BEFORE_MARK = re.compile(r"(?<=[^\W\d_]) +(?=[?!](?:\s|$|[»«›‹<>\"“”]))")
LONE_ZERO = re.compile(r"(?<![\d.,])\b0 (?=(?:daß|dass|du|ihr|wie|welch|weh|mein|meine|nein|ja|Gott|Herr)\b)")


def _repair_ocr_noise(paras):
    """Old e-books converted from scans carry typical OCR slips. Repair only the patterns that are safe:
    words torn apart by a space ("Schla fkammer"), "andern" misread as "ändern" (only in books where it
    clearly recurs), stray straight quotes in books set with «» or „“, and a lone 0 for the interjection O."""
    texts = [p["t"] for p in paras if p["k"] in ("p", "h")]
    joined = "\n".join(texts)
    fix_andern = len(ANDERN_AFTER_DET.findall(joined)) >= 3
    curly = sum(joined.count(c) for c in "«»„“")
    fix_quotes = curly >= 20 and joined.count('"') <= curly * 0.05
    fix_nested = "»" in joined and "«" in joined and joined.count(">") == joined.count("<") >= 2
    fixed = Counter()

    def is_compound(w):         # "Schlafkammer" = "Schlaf" + "kammer", though not listed as one word
        return any(_is_word(w[:k]) and _is_word(w[k:].capitalize()) for k in range(4, len(w) - 3))

    def candidate(t, m1, m2, torn_book):
        """The word two pieces make, if they are one word torn apart by a stray space; else None.
        Only two cases are trusted: a lone letter after a fragment ("auc h", "ih m") and two pieces that are
        both no words at all ("kle inen", "Kre matorium"). A real word next to a piece is left alone: in
        dialect ("bei de", "for mir") and in English ("to be") such pairs are genuine."""
        a, b = m1.group(0), m2.group(0)
        if t[m1.end():m2.start()] != " " or not b[0].islower() or len(a) > 14 or len(b) > 14:
            return None
        j = a + b
        if len(b) == 1:
            if len(a) < 2:
                return None
            wa = _is_word(a)
            # "auc h": always; "mi r" (a word + a letter) only in books visibly torn apart elsewhere,
            # since in dialect "hätte n Kopp" the letter is a word of its own
            return j if _is_word(j) and (not wa or (torn_book and _rank(j) <= 3000)) else None
        if len(a) < 2 or len(j) < 5 or _is_word(a):
            return None
        common = _rank(j) <= 20000               # "Augenb lick", "durchd ringend": the result is everyday German
        if _is_word(b):                          # a piece before a real word only when the whole is common
            return j if torn_book and common and len(a) >= 3 and _rank(a, "en") > 20000 and _is_word(j) else None
        if (_rank(a, "en") <= 20000 or _rank(b, "en") <= 20000) and not common:
            return None                          # English: "to be", "gets up"
        return j if (_is_word(j) or is_compound(j)) else None

    def strong(t):              # pieces that are no words on either side: a clear sign of OCR tearing
        toks = list(WORD_TOK.finditer(t))
        return sum(1 for x, y in zip(toks, toks[1:]) if candidate(t, x, y, False) and not _is_word(x.group(0)))

    torn_book = sum(strong(p["t"]) for p in paras if p["k"] in ("p", "h")) >= 3

    def join_split(t):
        toks = list(WORD_TOK.finditer(t))
        out, pos, i = [], 0, 0
        while i < len(toks) - 1:
            j = candidate(t, toks[i], toks[i + 1], torn_book)
            if j and i + 2 < len(toks):
                j2 = candidate(t, toks[i + 1], toks[i + 2], torn_book)
                if j2 and _rank(j2) < _rank(j):   # "war me in": "mein" is likelier than "warme"
                    j = None
            if j:
                out += [t[pos:toks[i].start()], j]
                pos = toks[i + 1].end()
                fixed["split"] += 1
                i += 2
                continue
            i += 1
        return "".join(out) + t[pos:]

    for p in paras:
        if p["k"] not in ("p", "h"):
            continue
        t = join_split(p["t"])
        if fix_andern:
            t, n1 = ANDERN_AFTER_DET.subn(lambda m: m.group(1) + " andern", t)
            t, n2 = ANDERN_BEFORE_NOUN.subn("andern", t)
            fixed["andern"] += n1 + n2
        if fix_quotes and t.count('"') == 1:
            t, n = STRAY_QUOTE.subn("", t)
            fixed["quote"] += n
        t, n = LONE_ZERO.subn("O ", t)
        fixed["zero"] += n
        t, n = SPACE_BEFORE_MARK.subn("", t)
        fixed["space"] += n
        if fix_nested:              # >Wilhelm Tell< in a book set with »…«: the inner quotes are ›…‹
            fixed["nested"] += t.count(">")
            t = t.replace(">", "›").replace("<", "‹")
        p["t"] = t
    return fixed


# ---- part headings that are not set larger than the text ---------------------------------
HEAD_WORD_RE = re.compile(r"^(vorwort|nachwort|einleitung|prolog|epilog|anhang|vorbemerkung|nachbemerkung|zueignung)\b", re.I)
SMALL_WORDS = {"vom", "von", "der", "die", "das", "des", "dem", "den", "und", "im", "in", "zu", "zum", "zur", "für",
               "mit", "nach", "auf", "über", "an", "am", "aus", "bei", "ein", "eine", "oder", "of", "the", "and"}


def _is_text_head(t):
    t = t.strip()
    if not t or len(t) > 60 or t[-1] in ".!?:;,»«\"'…)":
        return False
    letters = [c for c in t if c.isalpha()]
    if len(letters) >= 6 and len(t.split()) >= 2 and sum(c.isupper() for c in letters) >= 0.9 * len(letters):
        return True                     # DER WEG NACH HAUSE
    return len(t) <= 40 and bool(HEAD_WORD_RE.match(t))


def _head_title(t):
    letters = [c for c in t if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) >= 0.9 * len(letters):
        words = t.lower().split()
        t = " ".join(w if (i and w in SMALL_WORDS) else w[:1].upper() + w[1:] for i, w in enumerate(words))
    return t.strip()


def _chapters_from_text_heads(paras):
    heads = [i for i, p in enumerate(paras) if p["k"] in ("p", "h") and _is_text_head(p["t"])]
    if len(heads) < 2:
        return None
    chapters, front = [], paras[:heads[0]]
    for j, i in enumerate(heads):
        end = heads[j + 1] if j + 1 < len(heads) else len(paras)
        title = _head_title(paras[i]["t"])
        sub = paras[i + 1]["t"].strip() if i + 1 < end else ""
        if sub and len(sub) <= 40 and sub[-1] not in ".!?:;,»«\"'…" and not _is_text_head(sub):
            title = f"{title} · {sub}"
        chapters.append({"title": title, "paras": paras[i:end], "base": _head_title(paras[i]["t"])})
    if front:
        if len(front) <= 4 and sum(len(p["t"]) for p in front) < 300:
            chapters[0]["paras"] = front + chapters[0]["paras"]      # title page
        else:
            chapters.insert(0, {"title": "Vorspann", "paras": front, "base": "Vorspann"})
    return _close_inserted_documents(chapters, paras)


def _close_inserted_documents(chapters, paras):
    """A part set in another typeface (a treatise, letters, a diary inside a novel) ends where the
    book's own typeface resumes for good: the rest is the earlier narrative, continued."""
    body = Counter()
    for p in paras:
        if p.get("fn"):
            body[p["fn"]] += len(p["t"])
    if not body:
        return chapters
    main = body.most_common(1)[0][0]
    out = []
    for c in chapters:
        ps = c["paras"]
        s = next((k for k in range(min(4, len(ps))) if ps[k].get("fn") and ps[k]["fn"] != main), None)
        e = None
        if s is not None:
            e = next((k for k in range(s, len(ps)) if ps[k].get("fn") == main
                      and sum(len(q["t"]) for q in ps[k:k + 12] if q.get("fn") == main)
                      >= 0.8 * sum(len(q["t"]) for q in ps[k:k + 12])), None)
        if e is not None and e - s >= 10 and (ps[e - 1].get("pg", 0) - ps[s].get("pg", 0)) >= 3 \
                and (ps[-1].get("pg", 0) - ps[e].get("pg", 0)) >= 3:
            prev = next((x["base"] for x in reversed(out) if not x.get("inserted")), c["base"])
            out.append({**c, "paras": ps[:e], "inserted": True})
            out.append({"title": f"{prev} (Fortsetzung)", "paras": ps[e:], "base": prev})
        else:
            out.append(c)
    for c in out:
        c.pop("base", None); c.pop("inserted", None)
        c["page_sections"] = True
    return out


def parse_pdf(path: Path, ocr_bin: Path, progress=lambda f, m: None, stem=None):
    import pymupdf
    try:
        doc = pymupdf.open(str(path))
    except Exception as e:
        raise ImportError_(f"Could not open this PDF ({e}).")
    if doc.needs_pass:
        raise ImportError_("This PDF is password-protected.")
    n = doc.page_count
    meta = doc.metadata or {}
    probe = list(range(0, n, max(1, n // 25)))[:25] or [0]
    sample = [doc[i].get_text("text") for i in probe]
    avg = sum(len(t.strip()) for t in sample) / len(probe)
    # a hidden OCR layer from a scanning service (e.g. Internet Archive) is often poor:
    # lost umlauts, no fonts. Apple's reader does much better, so read the scan ourselves.
    glyphless = sum(1 for i in probe if any("GlyphLess" in (f[3] or "") for f in doc[i].get_fonts()))
    joined = " ".join(sample)
    no_umlauts = len(joined) > 4000 and re.search(r"\b(und|der|die|nicht)\b", joined) \
        and not re.search(r"[äöüßÄÖÜ]", joined)
    use_ocr = avg < 60 or ((glyphless >= len(probe) / 2 or no_umlauts) and Path(ocr_bin).exists())
    paras, ocr, skipped = None, use_ocr, []
    if not use_ocr:
        lines = []
        for i in range(n):
            lines.extend(_pdf_text_lines(doc[i], i))
            if i % 10 == 0:
                progress(0.05 + 0.85 * i / n, f"Reading page {i + 1} of {n}")
    else:
        progress(0.03, "Scanned book — recognising the text…")
        pages = _ocr_pages(path, ocr_bin, progress, n)
        if any(pg.get("mode") == "doc" for pg in pages):
            paras, skipped = _doc_pages_to_paras(pages)
        else:
            lines = [ln for pg in pages for ln in _page_lines(pg)]
    if paras is None:
        lines = _strip_headers_footers(lines, n)
        paras, _ = _lines_to_paras(lines, exact=not use_ocr) if lines else ([], 0)
    progress(0.91, "Tidying the text…")
    try:
        _repair_ocr_noise(paras)
    except Exception:
        pass                              # a repair must never stop an import
    progress(0.93, "Finding the chapters…")
    toc = doc.get_toc(simple=True)
    chapters = (_chapters_from_toc(paras, toc, n) if toc else None) \
        or _chapters_from_levels(paras) \
        or _chapters_from_headings(paras, n) \
        or _chapters_from_text_heads(paras) \
        or _chapters_by_pages(paras, n)
    title = (meta.get("title") or "").strip()
    if stem and " -- " in stem:          # "Title -- Author -- Publisher …" file names are curated
        title = ""
    if not title or title.lower() in ("untitled", "unknown") or title.lower().endswith((".doc", ".pdf", ".indd")):
        title = stem or path.stem
    title = re.split(r"\s+--\s+", title)[0].strip() or title     # "Title -- Author -- …" filenames
    title = re.sub(r"\s*\((german|deutsche|kindle|english)\s+(edition|ausgabe)\)\s*$", "", title, flags=re.I).strip() or title
    author = (meta.get("author") or "").strip() or None
    if not author or (stem and " -- " in stem):
        parts = re.split(r"\s+--\s+", stem or path.stem)
        if len(parts) > 1:
            author = parts[1][:80]
    if author and re.fullmatch(r"(author )?unknown|none|n/?a|anonymous", author.strip(), re.I):
        author = None
    cover = None
    try:
        pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(0.7, 0.7), alpha=False)
        cover = (pix.tobytes("jpeg"), ".jpg")
    except Exception:
        pass
    book = {"title": title, "author": author, "lang": "de", "format": "pdf", "ocr": ocr, "chapters": chapters,
            **({"skipped": skipped} if skipped else {})}
    return finish(book), cover


def parse_book(path: Path, ocr_bin: Path, progress=lambda f, m: None, name=None):
    ext = path.suffix.lower()
    stem = Path(name).stem if name else None
    if stem:
        stem = re.sub(r"\s*\((z-library|z-lib\.org|anna.s archive)\)\s*$", "", stem, flags=re.I).strip()
    if ext == ".epub":
        progress(0.1, "Reading the EPUB…")
        return parse_epub(path, stem)
    if ext == ".pdf":
        return parse_pdf(path, ocr_bin, progress, stem)
    raise ImportError_("Only EPUB and PDF books are supported.")
