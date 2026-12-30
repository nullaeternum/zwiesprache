"""Small made-up books for the tests."""
import zipfile

CONTAINER = ('<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
             '<rootfile full-path="c.opf"/></rootfiles></container>')


def epub(path, chapters, title="Probebuch"):
    """chapters: a list of XHTML bodies."""
    n = range(len(chapters))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/container.xml", CONTAINER)
        z.writestr("c.opf", '<package xmlns="http://www.idpf.org/2007/opf"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                   f'<dc:title>{title}</dc:title><dc:language>de</dc:language></metadata><manifest>'
                   + "".join(f'<item id="c{i}" href="c{i}.xhtml" media-type="application/xhtml+xml"/>' for i in n)
                   + '</manifest><spine>' + "".join(f'<itemref idref="c{i}"/>' for i in n) + '</spine></package>')
        for i, body in enumerate(chapters):
            z.writestr(f"c{i}.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>x</title></head>'
                                      f'<body>{body}</body></html>')
    return path


def novel(path, chapters=4, paras=40):
    """A book long enough to have many pages."""
    return epub(path, [f"<h1>Kapitel {c + 1}</h1>" + "".join(
        f"<p>Absatz {i} im Kapitel {c + 1}. Der alte Mann ging langsam nach Hause und dachte an die lange Reise, "
        "die er vor vielen Jahren gemacht hatte.</p>" for i in range(1, paras + 1)) for c in range(chapters)])
