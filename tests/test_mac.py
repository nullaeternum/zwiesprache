"""The Mac window: built from mac/main.swift and run with a stand-in engine and a home folder of its own,
so it never touches your library or the installed app. A window shows for a moment.
And reading a scan: mac/ocr.swift with Apple's text recognition, on made-up pages."""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import pymupdf

from backend import importer

ROOT = Path(__file__).resolve().parent.parent

# Loaded into the app under test: presses the window's close button once the engine is running.
CLOSER = """
#import <Cocoa/Cocoa.h>
static void closeWhenRunning(void) {
    if (![NSFileManager.defaultManager fileExistsAtPath:@(getenv("ZW_TEST_PID"))]) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC / 10), dispatch_get_main_queue(), ^{ closeWhenRunning(); });
        return;
    }
    [NSApp.windows.firstObject performClose:nil];
}
__attribute__((constructor)) static void start(void) {
    unsetenv("DYLD_INSERT_LIBRARIES");
    dispatch_async(dispatch_get_main_queue(), ^{ closeWhenRunning(); });
}
"""


class Window(unittest.TestCase):
    def test_closing_the_window_quits_cleanly_and_stops_the_engine(self):
        # macOS keeps the window's position under the program's name, outside the test's own home folder
        self.addCleanup(subprocess.run, ["defaults", "delete", "zw-window-test"], capture_output=True)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            app, closer, pid = tmp / "zw-window-test", tmp / "closer.dylib", tmp / "engine.pid"
            (tmp / "closer.m").write_text(CLOSER)
            subprocess.run(["swiftc", "-o", app, ROOT / "mac/main.swift"], check=True, capture_output=True)
            subprocess.run(["clang", "-dynamiclib", "-fobjc-arc", "-framework", "Cocoa", "-o", closer, tmp / "closer.m"],
                           check=True, capture_output=True)
            engine = tmp / "Library/Application Support/Zwiesprache/venv/bin/python"
            engine.parent.mkdir(parents=True)
            engine.write_text('#!/bin/sh\necho $$ > "$ZW_TEST_PID"\nexec sleep 60\n')
            engine.chmod(0o755)

            env = {**os.environ, "CFFIXED_USER_HOME": str(tmp), "ZW_TEST_PID": str(pid),
                   "DYLD_INSERT_LIBRARIES": str(closer),
                   "NSZombieEnabled": "YES"}       # using anything already freed stops the app and names it
            run = subprocess.run([app], env=env, capture_output=True, text=True, timeout=40)

            freed = [line for line in run.stderr.splitlines() if "deallocated" in line]
            self.assertEqual((run.returncode, freed), (0, []))
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid.read_text()), 0)


SCAN = [("Kapitel 1", ["Der alte Mann ging langsam nach Hause und dachte an die", "lange Reise, die er vor vielen Jahren gemacht hatte. Über den",
                       "Dächern hing noch Nebel, und in den Straßen war es still."]),
        ("Kapitel 2", ["Am nächsten Morgen kam ein Brief aus der Stadt. Niemand", "wollte ihn öffnen, bis die Großmutter die Brille aufsetzte und",
                       "sagte, dass man vor Papier keine Angst haben müsse."]),
        ("Kapitel 3", ["Später saßen sie zusammen am Tisch und hörten den Regen.", "Der Brief lag offen zwischen den Tellern, und jeder hatte",
                       "schon beschlossen, was er antworten würde."])]


def scan(path):
    """A PDF of slightly crooked grey pictures of pages, without any text in it."""
    out = pymupdf.open()
    for title, lines in SCAN:
        page = pymupdf.open().new_page(width=420, height=595)
        page.insert_text((165, 90), title, fontname="tibo", fontsize=17)
        page.insert_text((45, 150), lines, fontname="tiro", fontsize=12, lineheight=1.4)
        picture = page.get_pixmap(matrix=pymupdf.Matrix(200 / 72, 200 / 72).prerotate(0.4), colorspace=pymupdf.csGRAY)
        out.new_page(width=420, height=595).insert_image(pymupdf.Rect(0, 0, 420, 595), pixmap=picture)
    out.save(path)


class Scan(unittest.TestCase):
    def test_a_scan_is_read_with_new_and_with_older_developer_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            scan(tmp / "scan.pdf")
            builds = {name: subprocess.Popen(["swiftc", *flags, "-target", "arm64-apple-macos13", "-o", tmp / name, ROOT / "mac/ocr.swift"],
                                             stderr=subprocess.PIPE, text=True)
                      for name, flags in (("new", []), ("older", ["-D", "PLAIN_OCR"]))}
            for name, build in builds.items():
                with self.subTest(name):
                    self.assertEqual((build.communicate()[1] if build.wait() else "", build.returncode), ("", 0))
                    book = importer.parse_book(tmp / "scan.pdf", tmp / name)[0]
                    self.assertTrue(book["ocr"])
                    self.assertEqual([c["title"] for c in book["chapters"]], [t for t, _ in SCAN])
                    words = lambda t: re.findall(r"\w+", t)
                    for chapter, (_, lines) in zip(book["chapters"], SCAN):
                        read = words(" ".join(p["t"] for p in chapter["paras"] if p["k"] == "p"))
                        missing = [w for w in words(" ".join(lines)) if w not in read]
                        self.assertLessEqual(len(missing), 1, missing)


if __name__ == "__main__":
    unittest.main()
