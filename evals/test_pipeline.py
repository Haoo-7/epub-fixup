"""Synthetic-fixture regression tests for scripts/epub_weread_pipeline.py."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import posixpath
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from lxml import etree as ET

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import epub_weread_pipeline as pipe  # noqa: E402

CHECKER = SCRIPTS / "check_epub.py"


def _make_synthetic_epub(dest: Path) -> None:
    """Create a minimal synthetic EPUB 2 with multi-section chapter and cross-file notes."""
    container = b"""<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
    opf = b"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="BookId">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Synthetic Test Book</dc:title>
    <dc:creator>Test Author</dc:creator>
    <dc:language>zh-CN</dc:language>
    <dc:identifier id="BookId">urn:uuid:00000000-0000-4000-8000-000000000001</dc:identifier>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="ch1" href="text/ch01.html" media-type="application/xhtml+xml"/>
    <item id="notes" href="text/notes.html" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="ch1"/>
    <itemref idref="notes"/>
  </spine>
</package>"""
    ncx = b"""<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head><meta name="dtb:uid" content="urn:uuid:00000000-0000-4000-8000-000000000001"/></head>
  <docTitle><text>Synthetic Test Book</text></docTitle>
  <navMap>
    <navPoint id="np1" playOrder="1">
      <navLabel><text>Chapter 1</text></navLabel>
      <content src="text/ch01.html#sec-1"/>
      <navPoint id="np2" playOrder="2">
        <navLabel><text>Section 1.1</text></navLabel>
        <content src="text/ch01.html#1.1"/>
      </navPoint>
    </navPoint>
  </navMap>
</ncx>"""
    ch1 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <head><title>Chapter 1</title></head>
  <body>
    <h1 id="sec-1">Chapter 1</h1>
    <p>Intro text<sup><a id="r1" href="notes.html#n1">[1]</a></sup>.</p>
    <h2 id="1.1">Section 1.1</h2>
    <p>Section text<sup><a id="r2" href="notes.html#n2">[2]</a></sup>.</p>
  </body>
</html>""".encode("utf-8")
    notes = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <head><title>Notes</title></head>
  <body>
    <h1>Notes</h1>
    <p id="n1">First synthetic note. <a href="ch01.html#r1">Back</a></p>
    <p id="n2">Second synthetic note. <a href="ch01.html#r2">Back</a></p>
  </body>
</html>""".encode("utf-8")

    with ZipFile(dest, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", compress_type=ZIP_STORED)
        zf.writestr("META-INF/container.xml", container, compress_type=ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", opf, compress_type=ZIP_DEFLATED)
        zf.writestr("OEBPS/toc.ncx", ncx, compress_type=ZIP_DEFLATED)
        zf.writestr("OEBPS/text/ch01.html", ch1, compress_type=ZIP_DEFLATED)
        zf.writestr("OEBPS/text/notes.html", notes, compress_type=ZIP_DEFLATED)


class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_split_migrate_render_and_validate_synthetic_epub(self) -> None:
        src = self.root / "synthetic.epub"
        out = self.root / "fixed.epub"
        _make_synthetic_epub(src)

        book = pipe.read_epub_mem(src, deobfuscate=False)
        toc_tree = pipe.ncx_to_toc_tree(book)

        # Build NoteItems pointing to the two synthetic notes
        notes_root = book.roots["OEBPS/text/notes.html"]
        n_els = {p.get("id"): p for p in notes_root.findall(".//{" + pipe.X + "}p")}
        notes: list[pipe.NoteItem] = []
        ch_root = book.roots["OEBPS/text/ch01.html"]
        for idx, (rid, nid) in enumerate([("r1", "n1"), ("r2", "n2")], 1):
            a = ch_root.xpath(f'.//h:a[@id="{rid}"]', namespaces=pipe.NS)[0]
            p_clean = ET.Element("{" + pipe.X + "}p")
            p_clean.text = f"Synthetic note body {idx}."
            notes.append(
                pipe.NoteItem(
                    ref_file="OEBPS/text/ch01.html",
                    ref_el=a,
                    ref_id=rid,
                    target_id=nid,
                    label=f"[{idx}]",
                    ann_label=f"[{idx}]",
                    paragraphs=[p_clean],
                )
            )
            self.assertIn(nid, n_els)

        # Drop old separate notes file from spine
        book.spine = ["OEBPS/text/ch01.html"]
        del book.roots["OEBPS/text/notes.html"]

        renamed = pipe.ensure_unique_ids(book.roots, toc_tree, notes)
        self.assertTrue(any(r["old"] == "1.1" for r in renamed))

        pipe.split_book_by_toc(book, toc_tree, notes)
        self.assertEqual(len(book.spine), 2)
        self.assertEqual(len({n.ref_file for n in notes}), 2)

        opf_dir = posixpath.dirname(book.opf_name)
        base_dir = (opf_dir + "/") if opf_dir else ""
        notes_css = f"{base_dir}styles/notes.css"
        marker_dir = f"{base_dir}images/markers"
        _, marker_bytes = pipe.render_notes_and_markers(book, notes, notes_css, marker_dir)

        for fname in book.spine:
            pipe.normalize_xhtml_for_epub3(book.roots[fname], "Synthetic Test Book")
            head = book.roots[fname].find("h:head", pipe.NS)
            ET.SubElement(
                head,
                "{" + pipe.X + "}link",
                {"rel": "stylesheet", "type": "text/css", "href": pipe.relative_href(fname, notes_css)},
            )

        nav_name = f"{base_dir}nav.xhtml"
        ncx_name = f"{base_dir}toc.ncx"
        extra_items = [("notes-css", notes_css, "text/css")] + [
            (Path(p).stem, p, "image/png") for p in marker_bytes
        ]
        book.files[notes_css] = pipe.NOTES_CSS
        book.files.update(marker_bytes)

        uid = pipe.finalize_opf_epub3(book, "Synthetic Test Book", "Test Author", nav_name, ncx_name, extra_items)
        book.files[nav_name] = pipe.build_nav_xhtml(nav_name, "Synthetic Test Book", toc_tree)
        book.files[ncx_name] = pipe.build_ncx(ncx_name, uid, "Synthetic Test Book", toc_tree)
        book.files[book.opf_name] = ET.tostring(book.opf, encoding="utf-8", xml_declaration=True)
        for fname in book.spine:
            book.files[fname] = pipe.serialize_xhtml(book.roots[fname])
        for k in list(book.files):
            if k.endswith((".html", ".xhtml")) and k not in set(book.spine) | {nav_name}:
                del book.files[k]

        pipe.write_epub_zip(out, book.files)

        proc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(CHECKER), str(out), "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        res = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 0, res)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["warnings"], [], res)
        self.assertEqual(res["stats"]["noteref"], 2)
        self.assertEqual(res["stats"]["qqreader"], 2)
        self.assertEqual(res["stats"]["note_targets"], 2)

        with ZipFile(out) as zf:
            all_html = b"\n".join(zf.read(f) for f in book.spine)
            self.assertEqual(len(pipe.WEIRD_IMG_REGEX.findall(all_html)), 2)

    def test_deobfuscate_illegal_paths_and_scan_suspicious_chars(self) -> None:
        src = self.root / "obfuscated.epub"
        container = b"""<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
        opf = b"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="BookId">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Obfuscated Test</dc:title>
    <dc:creator>Test</dc:creator>
    <dc:language>zh-CN</dc:language>
    <dc:identifier id="BookId">urn:uuid:00000000-0000-4000-8000-000000000002</dc:identifier>
  </metadata>
  <manifest>
    <item id="css" href="Styles/s*:1.css" media-type="text/css"/>
    <item id="ch1" href="Text/ch*:1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="ch1"/></spine>
</package>"""
        ch1 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <head><title>Ch1</title><link rel="stylesheet" type="text/css" href="../Styles/s*:1.css"/></head>
  <body><p>Sample text with replacement \ufffd char.</p></body>
</html>""".encode("utf-8")
        with ZipFile(src, "w") as zf:
            zf.writestr("mimetype", b"application/epub+zip", compress_type=ZIP_STORED)
            zf.writestr("META-INF/container.xml", container, compress_type=ZIP_DEFLATED)
            zf.writestr("OEBPS/content.opf", opf, compress_type=ZIP_DEFLATED)
            zf.writestr("OEBPS/Styles/s*:1.css", b"body { margin: 0; }", compress_type=ZIP_DEFLATED)
            zf.writestr("OEBPS/Text/ch*:1.xhtml", ch1, compress_type=ZIP_DEFLATED)

        book = pipe.read_epub_mem(src, deobfuscate=True)
        self.assertEqual(book.spine, ["OEBPS/Text/sec-001.xhtml"])
        self.assertIn("OEBPS/Styles/style-001.css", book.files)
        findings = pipe.scan_suspicious_chars(book.roots, "Obfuscated Test")
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["codepoint"], "U+FFFD")

    def test_pick_font_env_override_missing_path_raises(self) -> None:
        missing = str(self.root / "nonexistent-font.ttc")
        with patch.dict(os.environ, {"EPUB_FIXUP_FONT": missing}):
            with self.assertRaises(FileNotFoundError):
                pipe.pick_font()


if __name__ == "__main__":
    unittest.main()
