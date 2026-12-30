import tempfile
import unittest
from pathlib import Path

from backend import importer
from tests import sample

W, H = 400.0, 600.0
PROSE = ["Der alte Mann ging langsam nach Hause und dachte", "an die lange Reise, die er vor vielen Jahren mit", "seinem Bruder gemacht hatte."]


def doc_page(n, lines, y0=100):
    """One page as Apple's document reader reports it."""
    return {"page": n, "w": W, "h": H, "mode": "doc", "paras": [
        {"lines": lines, "x0": 50, "y0": y0, "x1": 350, "y1": y0 + 12 * len(lines), "lh": 12, "title": False}]}


def line_page(n, lines):
    """One page where the document reader found nothing and plain lines were read instead."""
    return {"page": n, "w": W, "h": H, "lines": [
        {"t": t, "x0": 50, "y0": 100 + 14 * i, "x1": 350, "y1": 112 + 14 * i} for i, t in enumerate(lines)]}


class Epub(unittest.TestCase):
    def parse(self, *a, **k):
        with tempfile.TemporaryDirectory() as d:
            return importer.parse_epub(sample.epub(Path(d) / "b.epub", *a, **k))[0]

    def test_named_letters_survive_the_import(self):
        b = self.parse(["<p>Die T&uuml;r f&uuml;hrt&nbsp;zur Stra&szlig;e &ndash; &bdquo;sch&ouml;n&ldquo;.</p>"])
        self.assertEqual(b["chapters"][0]["paras"][0]["t"], "Die Tür führt zur Straße – „schön“.")

    def test_named_letters_survive_in_the_title(self):
        self.assertEqual(self.parse(["<p>Ein Satz.</p>"], title="Das M&auml;rchen")["title"], "Das Märchen")

    def test_escaped_markup_stays_text(self):
        b = self.parse(["<p>1 &lt; 2 &amp; 3 &gt; 2, geschrieben &amp;uuml;.</p>"])
        self.assertEqual(b["chapters"][0]["paras"][0]["t"], "1 < 2 & 3 > 2, geschrieben &uuml;.")


class ScannedPages(unittest.TestCase):
    def read(self, pages):
        return importer._doc_pages_to_paras(pages)

    def test_a_page_read_line_by_line_is_kept_in_its_place(self):
        paras, _ = self.read([doc_page(0, PROSE), line_page(1, ["Am nächsten Morgen kam der Brief aus der Stadt an,", "und niemand wollte ihn öffnen."]),
                              doc_page(2, PROSE)])
        self.assertEqual([p["pg"] for p in paras], [1, 2, 3])
        self.assertIn("und niemand wollte ihn öffnen.", paras[1]["t"])

    def test_a_page_left_out_is_reported(self):
        scraps = {"page": 1, "w": W, "h": H, "mode": "doc", "paras": [
            {"lines": [t], "x0": 50, "y0": 40 * i, "x1": 200, "y1": 40 * i + 10, "lh": 10, "title": False}
            for i, t in enumerate(["Erstes Buch", "Zweites Buch", "Drittes Buch", "Viertes Buch", "Fünftes Buch",
                                   "Sechstes Buch", "Siebtes Buch", "Achtes Buch", "Neuntes Buch"])]}
        _, skipped = self.read([doc_page(0, PROSE), scraps, doc_page(2, PROSE)])
        self.assertEqual(skipped, [2])

    def test_blank_and_continued_pages_are_not_reported(self):
        begun = ["Der alte Mann ging langsam nach Hause und dachte", "an die lange Reise, die er vor vielen Jahren mit"]
        paras, skipped = self.read([doc_page(0, begun), doc_page(1, ["seinem Bruder gemacht hatte, und an das Haus am", "Meer, in dem sie damals gewohnt hatten."]),
                                    {"page": 2, "w": W, "h": H, "mode": "doc", "paras": []}])
        self.assertEqual((len(paras), skipped), (1, []))
