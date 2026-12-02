#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Structural checker for an EPUB, tuned for Chinese ebooks with footnotes.

Usage:
  python check_epub.py book.epub [--json]

Checks:
  - mimetype is the first ZIP entry and stored uncompressed
  - container.xml / OPF / manifest / spine are consistent
  - every manifest file exists
  - every internal href / fragment resolves
  - no duplicate ids inside one XHTML file
  - every <img> src exists
  - semantic and legacy note references resolve to the correct targets
  - labels and backlinks match, including plain-text and cross-file notes
  - no nested links or blocks inside paragraphs

Exit code 0 = pass, 1 = problems found.
"""
import argparse
import json
import os
import posixpath
import re
import sys
import zipfile
from collections import Counter
from xml.etree import ElementTree as ET
from urllib.parse import unquote, urlsplit

XHTML_NS = "{http://www.w3.org/1999/xhtml}"
OPF_NS = "{http://www.idpf.org/2007/opf}"
DC_NS = "{http://purl.org/dc/elements/1.1/}"
EPUB_TYPE = "{http://www.idpf.org/2007/ops}type"


def tokens(el, attribute="class"):
    return set((el.get(attribute) or "").split())


def resolve(src, href):
    uri = urlsplit(href)
    if uri.scheme or uri.netloc:
        return None
    path = unquote(uri.path)
    full = posixpath.normpath(posixpath.join(posixpath.dirname(src), path)) if path else src
    return full, unquote(uri.fragment)


def check_annotations(roots, problems, warnings):
    targets = {}
    for name, root in roots.items():
        for el in root.iter():
            if el.get("id") and (
                tokens(el, EPUB_TYPE) & {"footnote", "endnote"}
                or tokens(el, "role") & {"doc-footnote", "doc-endnote"}
                or tokens(el) & {"footnote", "note-item", "ann-entry"}
            ):
                targets[(name, el.get("id"))] = el
    incoming = {key: [] for key in targets}
    refs = []
    for name, root in roots.items():
        for ref in root.iter(XHTML_NS + "a"):
            href = ref.get("href", "")
            key = resolve(name, href) if href else None
            recognized = (
                "noteref" in tokens(ref, EPUB_TYPE)
                or "doc-noteref" in tokens(ref, "role")
                or "noteref" in tokens(ref)
                or ("xref" in tokens(ref) and key in targets)
            )
            if not recognized:
                continue
            refs.append((name, ref))
            if key not in targets:
                problems.append("note reference has no recognized target: %s -> %s" % (name, href))
                continue
            incoming[key].append((name, ref))
            labels = [el for el in targets[key].iter() if tokens(el) & {"ann-label", "fn-num"}]
            if len(labels) > 1:
                problems.append("multiple labels in note: %s#%s" % key)
            elif labels and not list(ref.iter(XHTML_NS + "img")):
                label = "".join(labels[0].itertext()).strip()
                expected = "*" if label == "题注" else label
                if "".join(ref.itertext()).strip() != expected:
                    problems.append("reference label differs from note: %s -> %s" % (name, href))
    for key, target in targets.items():
        references = incoming[key]
        if not references:
            problems.append("orphan note: %s#%s" % key)
            continue
        expected = {(name, ref.get("id")) for name, ref in references if ref.get("id")}
        backs = [a for a in target.iter(XHTML_NS + "a")
                 if tokens(a) & {"xback", "note-back"} or "doc-backlink" in tokens(a, "role")]
        if not backs:
            warnings.append("note has no recognized backlink: %s#%s" % key)
        found = set()
        for back in backs:
            destination = resolve(key[0], back.get("href", ""))
            found.add(destination)
            if destination not in expected:
                problems.append("note backlink differs from source: %s#%s" % key)
        if backs and expected - found:
            problems.append("note backlink does not cover every reference: %s#%s" % key)
        if len(expected) != len(references):
            warnings.append("note reference without an id: %s#%s" % key)
    return {"noteref": len(refs), "aside": len(targets),
            "note_targets": len(targets),
            "shared_note_targets": sum(len(v) > 1 for v in incoming.values())}


def parse_xml(z, name):
    return ET.fromstring(z.read(name))


def _ensure_utf8_streams():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main():
    _ensure_utf8_streams()
    ap = argparse.ArgumentParser()
    ap.add_argument("epub")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    problems = []
    warnings = []
    stats = {}

    try:
        z = zipfile.ZipFile(args.epub)
    except Exception as e:
        return report(["cannot open EPUB: %s" % e], warnings, stats, args.json)

    names = z.namelist()
    duplicates = [name for name, count in Counter(names).items() if count > 1]
    if duplicates:
        problems.append("duplicate ZIP entries: %s" % duplicates[:5])
    if any("\\" in n or n.startswith("/") or ".." in n.split("/") for n in names):
        problems.append("unsafe ZIP path")
    try:
        corrupt = z.testzip()
        if corrupt:
            problems.append("ZIP CRC error: " + corrupt)
    except (RuntimeError, zipfile.BadZipFile) as e:
        problems.append("ZIP integrity error: %s" % e)

    # 1. mimetype
    if not names or names[0] != "mimetype":
        problems.append("mimetype is not the first ZIP entry")
    elif z.getinfo("mimetype").compress_type != zipfile.ZIP_STORED:
        problems.append("mimetype is compressed")
    elif z.read("mimetype") != b"application/epub+zip":
        problems.append("mimetype content is wrong")

    # 2. container -> OPF
    opf_path = None
    if "META-INF/container.xml" not in names:
        problems.append("missing META-INF/container.xml")
    else:
        try:
            c = parse_xml(z, "META-INF/container.xml")
            rootfile = c.find(".//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile")
            if rootfile is not None:
                opf_path = rootfile.get("full-path")
        except Exception as e:
            problems.append("container.xml parse error: %s" % e)
    if not opf_path:
        problems.append("no OPF path in container.xml")
        return report(problems, warnings, stats, args.json)
    if opf_path not in names:
        problems.append("OPF missing: %s" % opf_path)
        return report(problems, warnings, stats, args.json)

    try:
        opf = parse_xml(z, opf_path)
    except Exception as e:
        problems.append("OPF parse error: %s" % e)
        return report(problems, warnings, stats, args.json)

    base = posixpath.dirname(opf_path)
    manifest = {}
    for item in opf.iter(OPF_NS + "item"):
        iid = item.get("id")
        href = item.get("href")
        if iid and href:
            resolved = resolve(opf_path, href)
            if resolved is None:
                warnings.append("remote manifest resource: %s" % href)
                continue
            full = resolved[0]
            if iid in manifest:
                problems.append("duplicate manifest id: %s" % iid)
            manifest[iid] = {"href": href, "full": full,
                             "media": item.get("media-type", ""),
                             "properties": item.get("properties", "")}
            if full not in names:
                problems.append("manifest file missing: %s -> %s" % (iid, full))

    spine = [ir.get("idref") for ir in opf.iter(OPF_NS + "itemref")]
    for idref in spine:
        if idref not in manifest:
            problems.append("spine idref not in manifest: %s" % idref)

    # 3. XHTML checks
    xhtml = [n for n in names if n.endswith((".xhtml", ".html"))]
    ids_by_file = {}
    roots = {}
    hrefs = [(opf_path, r.get("href")) for r in opf.iter(OPF_NS + "reference") if r.get("href")]
    img_srcs = []
    noteref = qqreader = aside = 0
    leftover_note_links = 0

    for n in xhtml:
        try:
            root = parse_xml(z, n)
        except Exception as e:
            problems.append("XHTML parse error %s: %s" % (n, e))
            continue
        roots[n] = root
        for a in root.iter(XHTML_NS + "a"):
            if any(el is not a for el in a.iter(XHTML_NS + "a")):
                problems.append("nested link in %s" % n)
        block_tags = {XHTML_NS + tag for tag in
                      ["p", "div", "aside", "section", "blockquote", "ul", "ol", "table", "h1", "h2", "h3"]}
        for p in root.iter(XHTML_NS + "p"):
            if any(el is not p and el.tag in block_tags for el in p.iter()):
                problems.append("nested block inside paragraph in %s" % n)

        ids = []
        for el in root.iter():
            i = el.get("id")
            if i:
                ids.append(i)
        dup = [k for k, v in Counter(ids).items() if v > 1]
        if dup:
            problems.append("duplicate id in %s: %s" % (n, dup[:5]))
        ids_by_file[n] = set(ids)

        for a in root.iter(XHTML_NS + "a"):
            h = a.get("href") or ""
            if h and resolve(n, h) is not None:
                hrefs.append((n, h))
            if re.search(r"text00004\.html#", h):
                leftover_note_links += 1

        for img in root.iter(XHTML_NS + "img"):
            src = img.get("src")
            if src:
                img_srcs.append((n, src))
            cls = img.get("class") or ""
            if "qqreader-footnote" in cls:
                qqreader += 1
                if not img.get("data-wr-co"):
                    problems.append("qqreader img without data-wr-co in %s" % n)
                if not img.get("alt"):
                    problems.append("qqreader img without alt in %s" % n)

        for a in root.iter(XHTML_NS + "a"):
            if "noteref" in (a.get("class") or ""):
                noteref += 1
        for el in root.iter():
            cls = el.get("class") or ""
            if el.tag == XHTML_NS + "aside" and "footnote" in cls:
                aside += 1
            elif el.tag == XHTML_NS + "div" and "note-item" in cls:
                aside += 1

    for name in names:
        if not name.endswith(".ncx"):
            continue
        try:
            ncx = parse_xml(z, name)
            hrefs.extend((name, el.get("src")) for el in ncx.iter() if el.get("src"))
        except Exception as e:
            problems.append("NCX parse error %s: %s" % (name, e))

    # 4. resolve hrefs
    for src_file, target in hrefs:
        if target == "":
            continue
        resolved = resolve(src_file, target)
        if resolved is None:
            continue
        base_file, frag = resolved
        if base_file not in names:
            problems.append("broken link %s -> %s" % (src_file, target))
        elif frag and base_file in ids_by_file and frag not in ids_by_file[base_file]:
            problems.append("missing fragment %s -> %s" % (src_file, target))

    # 5. images
    for src_file, src in img_srcs:
        resolved = resolve(src_file, src)
        if resolved is None:
            continue
        full = resolved[0]
        if full not in names:
            problems.append("missing image %s -> %s" % (src_file, src))

    annotation_stats = check_annotations(roots, problems, warnings)

    stats.update({
        "files": len(names),
        "xhtml": len(xhtml),
        "manifest": len(manifest),
        "spine": len(spine),
        "noteref": noteref,
        "qqreader": qqreader,
        "aside": aside,
        "images": len(img_srcs),
    })
    stats.update(annotation_stats)
    z.close()
    return report(problems, warnings, stats, args.json)


def report(problems, warnings, stats, as_json):
    if as_json:
        print(json.dumps({"ok": not problems, "problems": problems,
                          "warnings": warnings, "stats": stats},
                         ensure_ascii=False, indent=2))
    else:
        print("EPUB check")
        print("  files: %s, xhtml: %s, manifest: %s, spine: %s"
              % (stats.get("files"), stats.get("xhtml"),
                 stats.get("manifest"), stats.get("spine")))
        print("  markers: %s, qqreader: %s, asides: %s"
              % (stats.get("noteref"), stats.get("qqreader"),
                 stats.get("aside")))
        for w in warnings:
            print("  WARN:", w)
        if problems:
            print("  FAIL: %d problem(s)" % len(problems))
            for p in problems:
                print("    -", p)
            return 1
        print("  PASS: no structural problems detected")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
