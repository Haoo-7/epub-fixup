"""Shared EPUB3 / WeRead-popup / MiuRead-6.2.1 / KOReader-inpage batch pipeline."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import posixpath
import re
from urllib.parse import unquote, urlsplit
from uuid import uuid4
import zipfile

from lxml import etree as ET
from PIL import Image, ImageDraw, ImageFont

X = "http://www.w3.org/1999/xhtml"
O = "http://www.idpf.org/2007/opf"
N = "http://www.daisy.org/z3986/2005/ncx/"
D = "http://purl.org/dc/elements/1.1/"
E = "http://www.idpf.org/2007/ops"
DCTERMS = "http://purl.org/dc/terms/"
XML_NS = "http://www.w3.org/XML/1998/namespace"

NS = {"h": X, "o": O, "n": N, "d": D, "epub": E}
ET.register_namespace("epub", E)

FONT_CANDIDATES = [
    "C:/Windows/Fonts/simsun.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Songti.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSerifCJK-Regular.ttc",
]

NOTES_CSS = b"""/* WeRead qqreader-footnote + KOReader footnote-inpage + MiuRead 6.2.1 semantic notes */
.annotations {
    margin-top: 1.8em;
    padding-top: 0.6em;
    border-top: 1px solid #ccc;
}
.annotations-title {
    font-size: 1em;
    margin: 0 0 0.6em 0;
}
.ann-entry {
    -cr-hint: footnote-inpage;
    margin: 0.35em 0;
    text-indent: 0;
    font-size: 0.9em;
    line-height: 1.55;
}
.ann-entry p {
    margin: 0.25em 0;
    text-indent: 0;
}
.ann-label {
    font-weight: bold;
    white-space: nowrap;
}
a.noteref, a.xref {
    text-decoration: none;
    white-space: nowrap;
}
a.xback {
    text-decoration: none;
    margin-left: 0.25em;
}
sup.ann-ref {
    font-size: 0.75em;
    line-height: 0;
    vertical-align: super;
}
sup.ann-ref a.xref > img.qqreader-footnote {
    height: 1em;
    width: auto;
    max-width: none;
    display: inline;
    vertical-align: baseline;
    border: 0;
}
"""

WEIRD_IMG_REGEX = re.compile(
    rb'<img[^>]+?data-wr-co="([^"]+?)"[^>]+?alt="([^"]+?)"[^>]+?qqreader-footnote[^>]+?>'
)


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def parse_xml(data: bytes, recover: bool = False) -> ET._Element:
    cleaned = data.replace(b"&nbsp;", b"&#160;")
    parser = ET.XMLParser(
        resolve_entities=False,
        load_dtd=False,
        no_network=True,
        recover=recover,
    )
    return ET.fromstring(cleaned, parser)


def text_of(el: ET._Element | None) -> str:
    if el is None:
        return ""
    return "".join(el.itertext())


def normalized_text(value: str) -> str:
    return re.sub(r"\s+", "", value)


def plain_note_text(elements: list[ET._Element]) -> str:
    parts = []
    for el in elements:
        c = deepcopy(el)
        for br in c.findall(".//{" + X + "}br"):
            br.tail = "\n" + (br.tail or "")
        t = re.sub(r"\s+", " ", text_of(c)).strip()
        if t:
            parts.append(t)
    return "\n".join(parts).strip()


def resolve_href(src: str, href: str) -> tuple[str, str] | None:
    uri = urlsplit(href)
    if uri.scheme or uri.netloc:
        return None
    path = unquote(uri.path)
    full = (
        posixpath.normpath(posixpath.join(posixpath.dirname(src), path))
        if path
        else src
    )
    return full, unquote(uri.fragment)


def relative_href(src: str, dest: str, fragment: str | None = None) -> str:
    if src == dest and fragment:
        return "#" + fragment
    rel = posixpath.relpath(dest, posixpath.dirname(src) or ".")
    return rel + ("#" + fragment if fragment else "")


def add_class(el: ET._Element, *classes: str) -> None:
    existing = el.get("class", "").split()
    merged = list(dict.fromkeys(existing + list(classes)))
    el.set("class", " ".join(merged))


def remove_contents(el: ET._Element) -> None:
    el.text = None
    for child in list(el):
        el.remove(child)


def set_namespace_tree(root: ET._Element, ns: str = X) -> None:
    for el in root.iter():
        if isinstance(el.tag, str) and not el.tag.startswith("{"):
            el.tag = "{" + ns + "}" + el.tag


@dataclass
class TocNode:
    label: str
    file: str
    frag: str = ""
    children: list["TocNode"] = field(default_factory=list)
    anchor_el: ET._Element | None = None  # resolved element in current DOM


@dataclass
class NoteItem:
    ref_file: str
    ref_el: ET._Element  # placeholder or existing <a>/<sup> where ref lives
    ref_id: str
    target_id: str
    label: str  # e.g. "[1]" or "*"
    ann_label: str  # e.g. "[1]" or "题注"
    paragraphs: list[ET._Element]  # clean <p> elements (no label/backlink)
    orig_target_file: str = ""
    orig_target_id: str = ""
    orig_note_text: str = ""
    parent_note: "NoteItem | None" = None


@dataclass
class BookState:
    files: dict[str, bytes]
    roots: dict[str, ET._Element]
    opf_name: str
    opf: ET._Element
    manifest: dict[str, dict[str, str]]
    spine: list[str]
    ncx_name: str | None
    ncx: ET._Element | None
    resource_origin_map: dict[str, str] = field(default_factory=dict)


def _safe_filename_ok(name: str) -> bool:
    return not re.search(r'[*?"<>|:\\]', name) and all(
        32 <= ord(c) < 127 or ord(c) > 127 for c in name
    )


def read_epub_mem(path: Path, deobfuscate: bool = False) -> BookState:
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        assert len(names) == len(set(names)), ("duplicate zip entries", path)
        raw_files = {n: zf.read(n) for n in names if not n.endswith("/")}

    container = parse_xml(raw_files["META-INF/container.xml"])
    opf_name = container.find(".//{*}rootfile").get("full-path")
    opf = parse_xml(raw_files[opf_name])
    opf_dir = posixpath.dirname(opf_name)

    manifest_raw: dict[str, dict[str, str]] = {}
    for item in opf.findall("o:manifest/o:item", NS):
        mid = item.get("id")
        href = item.get("href", "")
        resolved = resolve_href(opf_name, href)
        full = resolved[0] if resolved else href
        manifest_raw[mid] = {
            "href": href,
            "full": full,
            "media_type": item.get("media-type", ""),
            "properties": item.get("properties", ""),
        }

    spine_ids = [ir.get("idref") for ir in opf.findall("o:spine/o:itemref", NS)]
    ncx_item = next(
        (m for m in manifest_raw.values() if m["media_type"] == "application/x-dtbncx+xml"),
        None,
    )
    ncx_name = ncx_item["full"] if ncx_item else None

    resource_origin_map: dict[str, str] = {}
    if deobfuscate:
        # Map every non-META-INF file to clean ASCII paths under OEBPS/
        path_map: dict[str, str] = {}
        counters = Counter()
        for mid, m in manifest_raw.items():
            old_full = m["full"]
            if old_full in path_map:
                continue
            mt = m["media_type"]
            ext = posixpath.splitext(old_full)[1].lower()
            if mt == "application/x-dtbncx+xml" or old_full.endswith(".ncx"):
                new_full = "OEBPS/toc.ncx"
            elif mt == "text/css" or ext == ".css":
                counters["css"] += 1
                new_full = f"OEBPS/Styles/style-{counters['css']:03d}.css"
            elif mt.startswith("image/") or ext in {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}:
                counters["img"] += 1
                new_full = f"OEBPS/Images/img-{counters['img']:03d}{ext or '.bin'}"
            elif mt.startswith("font/") or "font" in mt or ext in {".ttf", ".otf", ".woff", ".woff2"}:
                counters["font"] += 1
                new_full = f"OEBPS/Fonts/font-{counters['font']:03d}{ext}"
            elif "html" in mt or ext in {".xhtml", ".html"}:
                counters["html"] += 1
                new_full = f"OEBPS/Text/sec-{counters['html']:03d}.xhtml"
            else:
                counters["misc"] += 1
                new_full = f"OEBPS/Misc/res-{counters['misc']:03d}{ext}"
            path_map[old_full] = new_full
            resource_origin_map[new_full] = old_full

        new_opf_name = "OEBPS/content.opf"
        new_files: dict[str, bytes] = {}
        for k, data in raw_files.items():
            if k == "META-INF/encryption.xml":
                continue
            if k in {"mimetype", "META-INF/container.xml"} or k.startswith("META-INF/"):
                new_files[k] = data
            elif k == opf_name:
                continue
            elif k in path_map:
                new_files[path_map[k]] = data
            else:
                # unmanifested file
                if _safe_filename_ok(k):
                    new_files[k] = data

        # Update container.xml
        cxml = parse_xml(raw_files["META-INF/container.xml"])
        cxml.find(".//{*}rootfile").set("full-path", new_opf_name)
        new_files["META-INF/container.xml"] = ET.tostring(
            cxml, encoding="utf-8", xml_declaration=True
        )

        # Rewrite href/src in HTML, OPF, NCX, and CSS url(...)
        def remap_ref(old_src: str, val: str) -> str:
            res = resolve_href(old_src, val)
            if res is None:
                return val
            tgt_old, frag = res
            tgt_new = path_map.get(tgt_old, tgt_old)
            src_new = path_map.get(old_src, new_opf_name if old_src == opf_name else old_src)
            return relative_href(src_new, tgt_new, frag or None)

        for old_full, new_full in list(path_map.items()):
            mt = next((m["media_type"] for m in manifest_raw.values() if m["full"] == old_full), "")
            if mt == "text/css" or new_full.endswith(".css"):
                css_txt = new_files[new_full].decode("utf-8", errors="replace")
                def _css_sub(match: re.Match[str]) -> str:
                    quote = match.group(1) or ""
                    url_v = match.group(2).strip()
                    if url_v.startswith(("data:", "http:", "https:")):
                        return match.group(0)
                    return f"url({quote}{remap_ref(old_full, url_v)}{quote})"
                css_txt = re.sub(r'url\(\s*([\'"]?)(.*?)\1\s*\)', _css_sub, css_txt)
                new_files[new_full] = css_txt.encode("utf-8")

        roots: dict[str, ET._Element] = {}
        for old_full, new_full in path_map.items():
            if new_full.endswith((".xhtml", ".html")):
                r = parse_xml(new_files[new_full], recover=True)
                set_namespace_tree(r, X)
                for el in r.iter():
                    for attr in ("href", "src", "{http://www.w3.org/1999/xlink}href"):
                        v = el.get(attr)
                        if v:
                            el.set(attr, remap_ref(old_full, v))
                roots[new_full] = r
                new_files[new_full] = ET.tostring(r, encoding="utf-8", xml_declaration=True)

        # Update OPF manifest & guide
        for item in opf.findall("o:manifest/o:item", NS):
            mid = item.get("id")
            old_full = manifest_raw[mid]["full"]
            new_full = path_map[old_full]
            item.set("href", relative_href(new_opf_name, new_full))
            manifest_raw[mid]["full"] = new_full
            manifest_raw[mid]["href"] = item.get("href")
        for ref in opf.findall("o:guide/o:reference", NS):
            v = ref.get("href")
            if v:
                ref.set("href", remap_ref(opf_name, v))
        opf_name = new_opf_name
        new_files[opf_name] = ET.tostring(opf, encoding="utf-8", xml_declaration=True)

        if ncx_name and ncx_name in path_map:
            new_ncx_name = path_map[ncx_name]
            ncx = parse_xml(new_files[new_ncx_name], recover=True)
            for c in ncx.findall(".//n:content", NS):
                v = c.get("src")
                if v:
                    c.set("src", remap_ref(ncx_name, v))
            ncx_name = new_ncx_name
            new_files[ncx_name] = ET.tostring(ncx, encoding="utf-8", xml_declaration=True)
        else:
            ncx = None
        files = new_files
    else:
        files = dict(raw_files)
        roots = {}
        for name, data in files.items():
            if name.endswith((".xhtml", ".html")):
                r = parse_xml(data, recover=True)
                set_namespace_tree(r, X)
                roots[name] = r
                resource_origin_map[name] = name
            else:
                resource_origin_map[name] = name
        ncx = parse_xml(files[ncx_name], recover=True) if ncx_name else None

    spine = [manifest_raw[sid]["full"] for sid in spine_ids if sid in manifest_raw]
    return BookState(
        files=files,
        roots=roots,
        opf_name=opf_name,
        opf=opf,
        manifest=manifest_raw,
        spine=spine,
        ncx_name=ncx_name,
        ncx=ncx,
        resource_origin_map=resource_origin_map,
    )


def ncx_to_toc_tree(book: BookState) -> list[TocNode]:
    if book.ncx is None or book.ncx_name is None:
        return []
    navmap = book.ncx.find("n:navMap", NS)
    if navmap is None:
        return []

    def build_nodes(parent: ET._Element) -> list[TocNode]:
        out: list[TocNode] = []
        for np in parent.findall("n:navPoint", NS):
            lbl = re.sub(r"\s+", " ", text_of(np.find("n:navLabel/n:text", NS))).strip()
            src = np.find("n:content", NS).get("src", "")
            res = resolve_href(book.ncx_name, src)
            if not res:
                continue
            fpath, frag = res
            out.append(
                TocNode(
                    label=lbl,
                    file=fpath,
                    frag=frag,
                    children=build_nodes(np),
                )
            )
        return out

    return build_nodes(navmap)


def iter_toc(nodes: list[TocNode], depth: int = 1):
    for node in nodes:
        yield depth, node
        yield from iter_toc(node.children, depth + 1)


def pick_font(explicit_font: str | Path | None = None) -> ImageFont.FreeTypeFont:
    chosen = explicit_font or os.environ.get("EPUB_FIXUP_FONT")
    if chosen:
        font_path = Path(chosen).expanduser()
        if not font_path.is_file():
            raise FileNotFoundError(f"Configured CJK font not found: {font_path}")
        return ImageFont.truetype(str(font_path), 72, index=0)
    win_dir = os.environ.get("WINDIR")
    candidates = list(FONT_CANDIDATES)
    if win_dir:
        candidates = [
            str(Path(win_dir) / "Fonts" / "simsun.ttc"),
            str(Path(win_dir) / "Fonts" / "msyh.ttc"),
        ] + candidates
    for p in candidates:
        if Path(p).exists():
            return ImageFont.truetype(p, 72, index=0)
    raise FileNotFoundError(
        "No usable CJK font found for note marker icons; set EPUB_FIXUP_FONT"
    )


def render_marker_png(label: str, font: ImageFont.FreeTypeFont) -> bytes:
    import io
    bbox = font.getbbox(label)
    w, h = max(1, bbox[2] - bbox[0]), max(1, bbox[3] - bbox[1])
    img = Image.new("RGBA", (w + 8, h + 8), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.text((4 - bbox[0], 4 - bbox[1]), label, font=font, fill=(46, 46, 46, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def ensure_unique_ids(roots: dict[str, ET._Element], toc_tree: list[TocNode], notes: list[NoteItem]) -> list[dict]:
    """Fix invalid XML/HTML5 IDs (e.g. starting with digit or containing spaces)."""
    renamed = []
    id_map: dict[tuple[str, str], str] = {}
    for fname, root in roots.items():
        used = {el.get("id") for el in root.iter() if el.get("id")}
        for el in root.iter():
            old_id = el.get("id")
            if not old_id:
                continue
            # HTML5 allows digits in id, but EPUB / CSS / XML IDs must have no whitespace,
            # and NCX / OPF XML IDs cannot start with digits. Normalize digit-leading or whitespace IDs.
            if re.match(r"^[0-9]", old_id) or re.search(r"\s", old_id):
                base = "sec-" + re.sub(r"[^A-Za-z0-9_.-]+", "-", old_id).strip("-")
                cand = base
                idx = 2
                while cand in used:
                    cand = f"{base}-{idx}"
                    idx += 1
                used.add(cand)
                el.set("id", cand)
                id_map[(fname, old_id)] = cand
                renamed.append({"file": fname, "old": old_id, "new": cand})
    if id_map:
        for fname, root in roots.items():
            for el in root.iter():
                for attr in ("href", "src"):
                    v = el.get(attr)
                    if not v:
                        continue
                    res = resolve_href(fname, v)
                    if res and res in id_map:
                        el.set(attr, relative_href(fname, res[0], id_map[res]))
        for _, node in iter_toc(toc_tree):
            if (node.file, node.frag) in id_map:
                node.frag = id_map[(node.file, node.frag)]
        for note in notes:
            if (note.ref_file, note.ref_id) in id_map:
                note.ref_id = id_map[(note.ref_file, note.ref_id)]
            if (note.orig_target_file, note.target_id) in id_map:
                note.target_id = id_map[(note.orig_target_file, note.target_id)]
    return renamed


def resolve_toc_anchors(book: BookState, toc_tree: list[TocNode]) -> None:
    """Resolve or assign anchor_el on each TocNode."""
    for _, node in iter_toc(toc_tree):
        root = book.roots.get(node.file)
        if root is None:
            continue
        if node.anchor_el is not None:
            continue
        if node.frag:
            hits = root.xpath("//*[@id=$id or @name=$id]", id=node.frag)
            if hits:
                node.anchor_el = hits[0]
                continue
        # Fallback: first heading in body
        body = root.find("h:body", NS)
        if body is not None:
            hs = body.xpath(".//h:h1|.//h:h2|.//h:h3", namespaces=NS)
            if hs:
                node.anchor_el = hs[0]
            else:
                for child in body:
                    if isinstance(child.tag, str):
                        node.anchor_el = child
                        break


def _ensure_el_id(root: ET._Element, el: ET._Element, prefix: str) -> str:
    cur = el.get("id")
    if cur:
        return cur
    used = {x.get("id") for x in root.iter() if x.get("id")}
    i = 1
    while f"{prefix}-{i:03d}" in used:
        i += 1
    new_id = f"{prefix}-{i:03d}"
    el.set("id", new_id)
    return new_id


def _split_subtree_in_place(container: ET._Element, target: ET._Element) -> ET._Element:
    """Split `container` in place right before `target`, returning the `after` container."""
    after = ET.Element(container.tag, {k: v for k, v in container.attrib.items() if k != "id"})
    found = False
    for child in list(container):
        if not found:
            if child is target:
                found = True
                container.remove(child)
                after.append(child)
            elif any(desc is target for desc in child.iter()):
                found = True
                c_after = _split_subtree_in_place(child, target)
                if len(child) == 0 and not (child.text and child.text.strip()):
                    container.remove(child)
                after.append(c_after)
        else:
            container.remove(child)
            after.append(child)
    return after


def split_book_by_toc(
    book: BookState,
    toc_tree: list[TocNode],
    notes: list[NoteItem],
) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
    """
    Split any spine XHTML containing >1 distinct TOC target element into separate XHTML files.
    Returns (file_origins, id_location_map).
    """
    resolve_toc_anchors(book, toc_tree)

    # Group TOC nodes by file in document order
    all_nodes = list(iter_toc(toc_tree))
    nodes_by_file: dict[str, list[tuple[int, TocNode]]] = {}
    for depth, node in all_nodes:
        nodes_by_file.setdefault(node.file, []).append((depth, node))

    file_origins: dict[str, str] = {f: f for f in book.roots}
    new_spine: list[str] = []
    split_groups: dict[str, list[tuple[str, ET._Element, int | None, TocNode | None]]] = {}

    for fname in book.spine:
        root = book.roots[fname]
        body = root.find("h:body", NS)
        file_nodes = nodes_by_file.get(fname, [])

        # Order anchor elements by document order inside body; deduplicate identical elements
        body_order = {el: idx for idx, el in enumerate(body.iter())}
        ordered: list[tuple[int, TocNode, ET._Element]] = []
        seen_els: set[ET._Element] = set()
        for depth, node in file_nodes:
            el = node.anchor_el
            if el is None or el not in body_order or el in seen_els:
                continue
            seen_els.add(el)
            ordered.append((depth, node, el))
        ordered.sort(key=lambda item: body_order[item[2]])

        if len(ordered) <= 1:
            # No split needed; still align heading tag if single TOC node points to a heading
            if len(ordered) == 1:
                depth, node, el = ordered[0]
                _normalize_toc_heading(el, depth)
                if not node.frag:
                    # Keep frag empty if it originally pointed to file top, unless needed
                    pass
                else:
                    node.frag = _ensure_el_id(root, el, "toc")
            new_spine.append(fname)
            split_groups[fname] = [(fname, root, ordered[0][0] if ordered else None, ordered[0][1] if ordered else None)]
            continue

        # Multiple TOC entries in this single file -> split right before ordered[1], ordered[2], ...
        # Work backwards from last split point so earlier indices remain valid!
        cur_body = deepcopy(body)
        # Map original elements to cloned elements in cur_body by preorder index
        orig_list = list(body.iter())
        cur_list = list(cur_body.iter())
        el_map = {orig_list[i]: cur_list[i] for i in range(len(orig_list))}

        chunks_bodies: list[tuple[ET._Element, int, TocNode]] = []
        for k in range(len(ordered) - 1, 0, -1):
            depth_k, node_k, orig_el_k = ordered[k]
            target_k = el_map[orig_el_k]
            after_b = _split_subtree_in_place(cur_body, target_k)
            chunks_bodies.append((after_b, depth_k, node_k))
        chunks_bodies.append((cur_body, ordered[0][0], ordered[0][1]))
        chunks_bodies.reverse()

        ext = posixpath.splitext(fname)[1] or ".xhtml"
        stem = fname[:-len(ext)]
        group_entries = []
        for idx, (chunk_body, depth_k, node_k) in enumerate(chunks_bodies):
            if idx == 0:
                out_name = fname
            else:
                out_name = f"{stem}-s{idx + 1:02d}.xhtml"
                while out_name in book.roots or out_name in file_origins:
                    out_name = f"{stem}-s{idx + 1:02d}-x.xhtml"
            new_root = deepcopy(root)
            old_b = new_root.find("h:body", NS)
            # Re-map el_map[ordered[idx][2]]? Since chunk_body IS the exact body we attach:
            new_root.replace(old_b, chunk_body)
            head_title = new_root.find("h:head/h:title", NS)
            if head_title is not None and node_k.label:
                head_title.text = node_k.label
            anchor_in_chunk = el_map[ordered[idx][2]]
            if anchor_in_chunk is not None:
                _normalize_toc_heading(anchor_in_chunk, depth_k)
                node_k.anchor_el = anchor_in_chunk
                node_k.frag = _ensure_el_id(new_root, anchor_in_chunk, f"toc-s{idx + 1}")
            node_k.file = out_name
            book.roots[out_name] = new_root
            file_origins[out_name] = fname
            new_spine.append(out_name)
            group_entries.append((out_name, new_root, depth_k, node_k))
        split_groups[fname] = group_entries

        # Also update any duplicate TOC nodes that shared the same anchor_el
        for _, node in all_nodes:
            if node.file == fname and node.anchor_el is not None:
                aid = node.anchor_el.get("id")
                if aid:
                    for out_name, new_root, _, _ in group_entries:
                        if new_root.xpath("//*[@id=$id]", id=aid):
                            node.file = out_name
                            node.frag = aid
                            break

    book.spine = new_spine

    # Build (orig_file, id) -> actual current file map and rewrite all internal links
    id_locations: dict[tuple[str, str], str] = {}
    for cur_file in book.spine:
        root = book.roots[cur_file]
        orig_file = file_origins[cur_file]
        for el in root.iter():
            eid = el.get("id")
            if eid:
                id_locations[(orig_file, eid)] = cur_file

    # Check non-spine HTML files if any
    for cur_file, root in book.roots.items():
        if cur_file in book.spine:
            continue
        orig_file = file_origins.get(cur_file, cur_file)
        for el in root.iter():
            eid = el.get("id")
            if eid and (orig_file, eid) not in id_locations:
                id_locations[(orig_file, eid)] = cur_file

    # Rewrite hrefs across all roots (except note refs which will be rebuilt)
    for cur_file, root in book.roots.items():
        orig_file = file_origins.get(cur_file, cur_file)
        for el in root.iter():
            for attr in ("href", "src", "{http://www.w3.org/1999/xlink}href"):
                val = el.get(attr)
                if not val:
                    continue
                res = resolve_href(orig_file, val)
                if res is None:
                    continue
                tgt_orig_file, frag = res
                if frag and (tgt_orig_file, frag) in id_locations:
                    dest_file = id_locations[(tgt_orig_file, frag)]
                    el.set(attr, relative_href(cur_file, dest_file, frag))
                elif tgt_orig_file in book.roots:
                    el.set(attr, relative_href(cur_file, tgt_orig_file, frag or None))

    # Update NoteItem.ref_file and ref_el to point into the split DOMs!
    resolved_notes: set[int] = set()

    def resolve_note_ref_file(note: NoteItem) -> str:
        if id(note) in resolved_notes:
            return note.ref_file
        if note.parent_note is not None:
            note.ref_file = resolve_note_ref_file(note.parent_note)
            resolved_notes.add(id(note))
            return note.ref_file
        new_ref_file = id_locations.get((note.ref_file, note.ref_id))
        assert new_ref_file is not None, f"Lost ref during split: {note.ref_file}#{note.ref_id}"
        hits = book.roots[new_ref_file].xpath("//*[@id=$id]", id=note.ref_id)
        assert len(hits) == 1, f"Ambiguous ref after split: {new_ref_file}#{note.ref_id}"
        note.ref_file = new_ref_file
        note.ref_el = hits[0]
        resolved_notes.add(id(note))
        return new_ref_file

    for note in notes:
        resolve_note_ref_file(note)

    # Ensure every TOC node's file/frag points to actual resolved location
    for _, node in iter_toc(toc_tree):
        if node.frag:
            # Find where node.frag actually lives now
            if node.file in book.roots and book.roots[node.file].xpath("//*[@id=$id]", id=node.frag):
                continue
            for cand_file, root in book.roots.items():
                if root.xpath("//*[@id=$id]", id=node.frag):
                    node.file = cand_file
                    break

    return file_origins, id_locations


def _normalize_toc_heading(el: ET._Element, depth: int) -> None:
    """Ensure heading tag matches TOC depth (h1/h2/h3) so MiuRead SemanticNotes.heading_level works."""
    target_tag = "{" + X + "}" + f"h{min(3, max(1, depth))}"
    if el.tag == target_tag:
        return
    local = ET.QName(el).localname if isinstance(el.tag, str) else ""
    if local in {"h1", "h2", "h3", "h4", "h5", "h6", "p", "div"}:
        # Preserve original tag name as a class hint if useful, plus existing class
        el.tag = target_tag


def render_notes_and_markers(
    book: BookState,
    notes: list[NoteItem],
    notes_css_name: str,
    marker_dir: str,
) -> tuple[dict[str, int], dict[str, bytes]]:
    """
    Place canonical semantic footnotes into each ref's own XHTML file,
    generate Pillow marker PNGs, and attach qqreader-footnote <img> markers.
    """
    # Check duplicate ref_ids or target_ids within same file
    notes_by_file: dict[str, list[NoteItem]] = {}
    for n in notes:
        notes_by_file.setdefault(n.ref_file, []).append(n)

    used_labels = sorted({n.label for n in notes})
    font = pick_font()
    marker_files: dict[str, str] = {}
    marker_bytes: dict[str, bytes] = {}
    for lbl in used_labels:
        if lbl == "*":
            key = "star"
        elif lbl.startswith("[") and lbl.endswith("]"):
            key = re.sub(r"[^A-Za-z0-9_-]", "", lbl[1:-1]) or "sym"
        else:
            key = f"sym-{abs(hash(lbl)) % 100000}"
        path = f"{marker_dir}/fn-{key}.png"
        marker_files[lbl] = path
        marker_bytes[path] = render_marker_png(lbl, font)

    # Ensure unique target_id per file
    for fname, file_notes in notes_by_file.items():
        root = book.roots[fname]
        used_ids = {el.get("id") for el in root.iter() if el.get("id")}
        for n in file_notes:
            if not n.target_id or n.target_id in used_ids:
                cand = n.target_id or f"fn-note-{n.ref_id}"
                while cand in used_ids:
                    cand = cand + "-fn"
                n.target_id = cand
            used_ids.add(n.target_id)

    # Precompute plain text BEFORE modifying nested ref_els inside paragraphs
    precomputed_alt: dict[int, str] = {}
    for n in notes:
        plain = plain_note_text(n.paragraphs)
        if not plain:
            plain = n.ann_label
        precomputed_alt[id(n)] = f"{n.ann_label} {plain}".strip()

    global_co = 0
    for fname in book.spine:
        file_notes = notes_by_file.get(fname, [])
        if not file_notes:
            continue
        root = book.roots[fname]
        body = root.find("h:body", NS)
        ann_div = ET.SubElement(body, "{" + X + "}div", {"class": "annotations"})
        h2_title = ET.SubElement(ann_div, "{" + X + "}h2", {"class": "annotations-title"})
        h2_title.text = "注释"

        for n in file_notes:
            global_co += 1
            alt_text = precomputed_alt[id(n)]

            a_el = n.ref_el
            if a_el.tag != "{" + X + "}a":
                found_a = a_el.find(".//{" + X + "}a")
                if found_a is not None:
                    a_el = found_a
            parent = a_el.getparent()
            if parent is not None and parent.tag == "{" + X + "}sup":
                add_class(parent, "ann-ref")
            elif parent is not None:
                idx = list(parent).index(a_el)
                sup = ET.Element("{" + X + "}sup", {"class": "ann-ref"})
                sup.tail = a_el.tail
                a_el.tail = None
                parent.remove(a_el)
                sup.append(a_el)
                parent.insert(idx, sup)

            a_el.attrib.clear()
            a_el.set("class", "xref noteref")
            a_el.set("id", n.ref_id)
            a_el.set("href", "#" + n.target_id)
            a_el.set("{" + E + "}type", "noteref")
            a_el.set("role", "doc-noteref")
            remove_contents(a_el)

            img = ET.SubElement(a_el, "{" + X + "}img")
            # CRITICAL attribute order for WeRead regex: data-wr-co -> alt -> class -> src
            img.set("data-wr-co", str(global_co))
            img.set("alt", alt_text)
            img.set("class", "qqreader-footnote")
            img.set("src", relative_href(fname, marker_files[n.label]))

            # Use live n.paragraphs (already detached clones) so nested ref_el updates stay attached
            paras = list(n.paragraphs)
            if not paras:
                p0 = ET.Element("{" + X + "}p")
                p0.text = n.ann_label
                paras = [p0]

            if len(paras) == 1:
                p = paras[0]
                p.tag = "{" + X + "}p"
                p.set("id", n.target_id)
                add_class(p, "ann-entry")
                p.set("{" + E + "}type", "footnote")
                p.set("role", "doc-footnote")
                # Prepend <span class="ann-label">[N]</span>&#160;
                lbl_span = ET.Element("{" + X + "}span", {"class": "ann-label"})
                lbl_span.text = n.ann_label
                lbl_span.tail = "\u00a0" + (p.text or "")
                p.text = None
                p.insert(0, lbl_span)
                # Append backlink at end
                back = ET.SubElement(
                    p,
                    "{" + X + "}a",
                    {"class": "xback", "href": "#" + n.ref_id, "role": "doc-backlink"},
                )
                back.text = "↩"
                ann_div.append(p)
            else:
                div = ET.SubElement(
                    ann_div,
                    "{" + X + "}div",
                    {
                        "class": "ann-entry",
                        "id": n.target_id,
                        "{" + E + "}type": "footnote",
                        "role": "doc-footnote",
                    },
                )
                first_p = paras[0]
                first_p.tag = "{" + X + "}p"
                lbl_span = ET.Element("{" + X + "}span", {"class": "ann-label"})
                lbl_span.text = n.ann_label
                lbl_span.tail = "\u00a0" + (first_p.text or "")
                first_p.text = None
                first_p.insert(0, lbl_span)
                for p in paras:
                    p.tag = "{" + X + "}p"
                    div.append(p)
                last_p = paras[-1]
                back = ET.SubElement(
                    last_p,
                    "{" + X + "}a",
                    {"class": "xback", "href": "#" + n.ref_id, "role": "doc-backlink"},
                )
                back.text = "↩"

        # Link stylesheet
        head = root.find("h:head", NS)
        if head is not None:
            href_css = relative_href(fname, notes_css_name)
            existing_links = [l.get("href") for l in head.findall("h:link", NS)]
            if href_css not in existing_links:
                ET.SubElement(
                    head,
                    "{" + X + "}link",
                    {"rel": "stylesheet", "type": "text/css", "href": href_css},
                )

    return {"total_notes": global_co, "marker_images": len(marker_bytes)}, marker_bytes


def normalize_xhtml_for_epub3(root: ET._Element, fallback_title: str = "Document") -> None:
    """Clean EPUB 2 HTML quirks so every XHTML validates cleanly under EPUB 3.0 / EPUBCheck 5.4.0."""
    root.set("lang", "zh-CN")
    root.set("{" + XML_NS + "}lang", "zh-CN")

    head = root.find("h:head", NS)
    if head is None:
        head = ET.Element("{" + X + "}head")
        root.insert(0, head)

    # Fix meta http-equiv="Content-Type" -> remove (xml declaration already sets utf-8)
    for meta in list(head.findall("h:meta", NS)):
        if (meta.get("http-equiv") or "").lower() == "content-type":
            head.remove(meta)
        elif (meta.get("name") or "").lower() == "calibre:charset":
            head.remove(meta)

    title_el = head.find("h:title", NS)
    if title_el is None:
        title_el = ET.SubElement(head, "{" + X + "}title")
    if not (title_el.text or "").strip():
        title_el.text = fallback_title

    # Clean obsolete HTML5 attributes & elements
    # Map <center> -> <div style="text-align:center;">
    for center in list(root.findall(".//{" + X + "}center")):
        center.tag = "{" + X + "}div"
        st = center.get("style", "")
        center.set("style", ("text-align:center;" + st).strip())

    # Map <font ...> -> <span ...>
    for font in list(root.findall(".//{" + X + "}font")):
        font.tag = "{" + X + "}span"
        styles = []
        if font.get("color"):
            styles.append(f"color:{font.attrib.pop('color')};")
        if font.get("face"):
            styles.append(f"font-family:{font.attrib.pop('face')};")
        font.attrib.pop("size", None)
        if styles:
            font.set("style", ("".join(styles) + font.get("style", "")).strip())

    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        local = ET.QName(el).localname

        # <a name="..."> -> id
        if local == "a":
            if "name" in el.attrib:
                name_v = el.attrib.pop("name")
                if not el.get("id") and name_v:
                    el.set("id", name_v)
            # No empty target="_self" or invalid target issues; pop obsolete rev/charset
            el.attrib.pop("rev", None)
            el.attrib.pop("charset", None)

        # Obsolete align/border/cellpadding/cellspacing/valign/bgcolor/width/height
        if local in {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th", "tr", "table"}:
            if "align" in el.attrib:
                al = el.attrib.pop("align").lower()
                if al in {"left", "right", "center", "justify"}:
                    st = el.get("style", "")
                    if "text-align" not in st:
                        el.set("style", (f"text-align:{al};" + st).strip())
            if "valign" in el.attrib:
                val = el.attrib.pop("valign").lower()
                st = el.get("style", "")
                if "vertical-align" not in st:
                    el.set("style", (f"vertical-align:{val};" + st).strip())
            if "bgcolor" in el.attrib:
                bg = el.attrib.pop("bgcolor")
                st = el.get("style", "")
                el.set("style", (f"background-color:{bg};" + st).strip())

        if local in {"table", "td", "th", "tr", "col", "colgroup", "hr"}:
            for attr in ("border", "cellpadding", "cellspacing", "width", "height", "size", "noshade", "align", "frame", "rules"):
                el.attrib.pop(attr, None)

        if local == "img":
            el.attrib.pop("border", None)
            el.attrib.pop("align", None)
            el.attrib.pop("hspace", None)
            el.attrib.pop("vspace", None)
            for dim in ("width", "height"):
                dv = el.get(dim)
                if dv is not None and not re.fullmatch(r"\d+", dv.strip()):
                    el.attrib.pop(dim)
                    st = el.get("style", "")
                    if f"{dim}:" not in st:
                        el.set("style", (f"{dim}:{dv};" + st).strip())
            if "alt" not in el.attrib:
                el.set("alt", "")

        if "style" in el.attrib:
            st_val = el.get("style", "").lstrip()
            if st_val.startswith(">"):
                el.set("style", st_val.lstrip(">").strip())

        if local == "ol" or local == "ul":
            el.attrib.pop("type", None)

        # Convert invalid <h1>..<h6> containing block elements (<p>, <hr>, <div>) into <div>
        if local in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            if any(
                isinstance(c.tag, str) and ET.QName(c).localname in {"p", "div", "hr", "table", "ul", "ol"}
                for c in el
            ):
                el.tag = "{" + X + "}div"

        # Wrap direct <col> children of <table> inside <colgroup>
        if local == "table":
            cols = [c for c in el if isinstance(c.tag, str) and ET.QName(c).localname == "col"]
            if cols:
                cg = ET.Element("{" + X + "}colgroup")
                first_idx = list(el).index(cols[0])
                for c in cols:
                    el.remove(c)
                    cg.append(c)
                el.insert(first_idx, cg)

        # Remove nested <p> inside <p> if any legacy file had one (unwrap inner <p> -> <span>)
        if local == "p":
            for desc in list(el.iterdescendants()):
                if isinstance(desc.tag, str) and ET.QName(desc).localname == "p":
                    desc.tag = "{" + X + "}span"
                    add_class(desc, "inline-p")
                elif isinstance(desc.tag, str) and ET.QName(desc).localname in {"div", "blockquote"}:
                    desc.tag = "{" + X + "}span"

        # Fix nested <a> inside <a> (unwrap inner <a> to <span>)
        if local == "a":
            for desc in list(el.iterdescendants()):
                if isinstance(desc.tag, str) and ET.QName(desc).localname == "a":
                    desc.tag = "{" + X + "}span"
                    desc.attrib.pop("href", None)


def serialize_xhtml(root: ET._Element) -> bytes:
    """Serialize with proper xmlns and xmlns:epub on root."""
    # Rebuild root with nsmap={None: X, "epub": E} so lxml emits clean default + epub prefixes
    new_root = ET.Element(root.tag, dict(root.attrib), nsmap={None: X, "epub": E})
    new_root.text = root.text
    for ch in root:
        new_root.append(deepcopy(ch))
    return ET.tostring(
        new_root,
        encoding="utf-8",
        xml_declaration=True,
        doctype="<!DOCTYPE html>",
    )


def build_nav_xhtml(nav_name: str, book_title: str, toc_tree: list[TocNode]) -> bytes:
    root = ET.Element("{" + X + "}html", nsmap={None: X, "epub": E})
    root.set("lang", "zh-CN")
    root.set("{" + XML_NS + "}lang", "zh-CN")
    head = ET.SubElement(root, "{" + X + "}head")
    ET.SubElement(head, "{" + X + "}title").text = f"{book_title} - 目录"
    body = ET.SubElement(root, "{" + X + "}body")
    nav = ET.SubElement(body, "{" + X + "}nav", {"{" + E + "}type": "toc", "id": "toc"})
    ET.SubElement(nav, "{" + X + "}h1").text = "目录"

    def add_items(parent: ET._Element, nodes: list[TocNode]) -> None:
        ol = ET.SubElement(parent, "{" + X + "}ol")
        for n in nodes:
            li = ET.SubElement(ol, "{" + X + "}li")
            a = ET.SubElement(
                li,
                "{" + X + "}a",
                {"href": relative_href(nav_name, n.file, n.frag or None)},
            )
            a.text = n.label or "章节"
            if n.children:
                add_items(li, n.children)

    add_items(nav, toc_tree)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True, doctype="<!DOCTYPE html>")


def build_ncx(ncx_name: str, uid: str, book_title: str, toc_tree: list[TocNode]) -> bytes:
    max_d = max((d for d, _ in iter_toc(toc_tree)), default=1)
    root = ET.Element("{" + N + "}ncx", {"version": "2005-1"}, nsmap={None: N})
    head = ET.SubElement(root, "{" + N + "}head")
    ET.SubElement(head, "{" + N + "}meta", {"name": "dtb:uid", "content": uid})
    ET.SubElement(head, "{" + N + "}meta", {"name": "dtb:depth", "content": str(max_d)})
    ET.SubElement(head, "{" + N + "}meta", {"name": "dtb:totalPageCount", "content": "0"})
    ET.SubElement(head, "{" + N + "}meta", {"name": "dtb:maxPageNumber", "content": "0"})
    doc_title = ET.SubElement(root, "{" + N + "}docTitle")
    ET.SubElement(doc_title, "{" + N + "}text").text = book_title
    nav_map = ET.SubElement(root, "{" + N + "}navMap")

    order = 0

    def add_points(parent: ET._Element, nodes: list[TocNode]) -> None:
        nonlocal order
        for n in nodes:
            order += 1
            np = ET.SubElement(
                parent,
                "{" + N + "}navPoint",
                {"id": f"navPoint-{order}", "playOrder": str(order)},
            )
            nl = ET.SubElement(np, "{" + N + "}navLabel")
            ET.SubElement(nl, "{" + N + "}text").text = n.label or "章节"
            ET.SubElement(
                np,
                "{" + N + "}content",
                {"src": relative_href(ncx_name, n.file, n.frag or None)},
            )
            if n.children:
                add_points(np, n.children)

    add_points(nav_map, toc_tree)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def finalize_opf_epub3(
    book: BookState,
    title: str,
    creator: str,
    nav_name: str,
    ncx_name: str,
    extra_manifest_items: list[tuple[str, str, str]],
) -> str:
    """Update OPF to valid EPUB 3.0, return new publication UUID."""
    opf = book.opf
    opf.set("version", "3.0")
    uid_id = opf.get("unique-identifier") or "BookId"
    opf.set("unique-identifier", uid_id)

    metadata = opf.find("o:metadata", NS)
    # Clean title & creator
    t_el = metadata.find("d:title", NS)
    if t_el is None:
        t_el = ET.SubElement(metadata, "{" + D + "}title")
    t_el.text = title
    c_el = metadata.find("d:creator", NS)
    if c_el is None:
        c_el = ET.SubElement(metadata, "{" + D + "}creator")
    c_el.text = creator

    lang_el = metadata.find("d:language", NS)
    if lang_el is None:
        lang_el = ET.SubElement(metadata, "{" + D + "}language")
    if not (lang_el.text or "").strip():
        lang_el.text = "zh-CN"

    # Unique identifier
    ident_el = None
    for el in metadata.findall("d:identifier", NS):
        if el.get("id") == uid_id:
            ident_el = el
            break
    if ident_el is None:
        ident_el = ET.SubElement(metadata, "{" + D + "}identifier", {"id": uid_id})
    new_uid = "urn:uuid:" + str(uuid4())
    ident_el.text = new_uid
    ident_el.attrib.pop("{" + O + "}scheme", None)

    # Remove old EPUB 2 opf:scheme attributes on identifiers and invalid metadata attrs
    for el in list(metadata):
        for k in list(el.attrib):
            if k.startswith("{" + O + "}"):
                del el.attrib[k]
        # Remove empty meta tags or invalid calibre date meta if empty
        if el.tag == "{" + O + "}meta" and el.get("property") == "dcterms:modified":
            metadata.remove(el)

    # Remove duplicate d:date (EPUB 3 allows at most one dc:date)
    kept_date = False
    for d_el in list(metadata.findall("d:date", NS)):
        val = (d_el.text or "").strip()
        if not val or not re.match(r"^\d{4}(-\d{2}(-\d{2})?)?$", val) or kept_date:
            metadata.remove(d_el)
        else:
            kept_date = True

    # Remove <meta refines="#..."> pointing to non-existent metadata ids
    meta_ids = {el.get("id") for el in metadata if el.get("id")}
    for m_el in list(metadata.findall("o:meta", NS)):
        ref = m_el.get("refines")
        if ref and ref.lstrip("#") not in meta_ids:
            metadata.remove(m_el)

    mod_meta = ET.SubElement(metadata, "{" + O + "}meta", {"property": "dcterms:modified"})
    mod_meta.text = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Remove obsolete EPUB 2 <tours> element if present
    for tours in list(opf.findall("o:tours", NS)):
        opf.remove(tours)

    # Find cover meta id if any
    cover_id = None
    for m in metadata.findall("o:meta", NS):
        if m.get("name") == "cover" and m.get("content"):
            cover_id = m.get("content")

    # Rebuild manifest cleanly from existing non-html/non-ncx items + current spine + nav + extra
    old_manifest = opf.find("o:manifest", NS)
    existing_by_full = {
        m["full"]: (mid, m) for mid, m in book.manifest.items()
    }
    new_manifest = ET.Element("{" + O + "}manifest")
    used_ids: set[str] = set()

    def alloc_id(prefix: str, preferred: str | None = None) -> str:
        if preferred and re.match(r"^[A-Za-z_][A-Za-z0-9_.-]*$", preferred) and preferred not in used_ids:
            used_ids.add(preferred)
            return preferred
        i = 1
        while f"{prefix}{i}" in used_ids:
            i += 1
        val = f"{prefix}{i}"
        used_ids.add(val)
        return val

    # 1. Spine XHTML items
    spine_idrefs: list[str] = []
    for idx, fpath in enumerate(book.spine, 1):
        old_entry = existing_by_full.get(fpath)
        pref_id = old_entry[0] if old_entry else f"sec-{idx:04d}"
        mid = alloc_id("sec-", pref_id)
        item_attrs = {
            "id": mid,
            "href": relative_href(book.opf_name, fpath),
            "media-type": "application/xhtml+xml",
        }
        root = book.roots.get(fpath)
        if root is not None and root.xpath(".//svg:svg", namespaces={"svg": "http://www.w3.org/2000/svg"}):
            item_attrs["properties"] = "svg"
        ET.SubElement(new_manifest, "{" + O + "}item", item_attrs)
        spine_idrefs.append(mid)

    # 2. Nav document
    nav_id = alloc_id("nav")
    ET.SubElement(
        new_manifest,
        "{" + O + "}item",
        {
            "id": nav_id,
            "href": relative_href(book.opf_name, nav_name),
            "media-type": "application/xhtml+xml",
            "properties": "nav",
        },
    )

    # 3. NCX document
    ncx_id = alloc_id("ncx")
    ET.SubElement(
        new_manifest,
        "{" + O + "}item",
        {
            "id": ncx_id,
            "href": relative_href(book.opf_name, ncx_name),
            "media-type": "application/x-dtbncx+xml",
        },
    )

    # 4. Non-spine original resources (CSS, images, fonts, etc., excluding old nav/ncx)
    seen_full = set(book.spine) | {nav_name, ncx_name}
    for mid_old, m in book.manifest.items():
        full = m["full"]
        if full in seen_full:
            continue
        # Skip old nav/ncx or non-spine obsolete htmls not in roots
        if m["media_type"] == "application/x-dtbncx+xml" or "nav" in m.get("properties", "").split():
            continue
        if full.endswith((".xhtml", ".html")) and full not in book.roots:
            continue
        seen_full.add(full)
        nid = alloc_id("res-", mid_old)
        attrs = {
            "id": nid,
            "href": relative_href(book.opf_name, full),
            "media-type": m["media_type"] or "application/octet-stream",
        }
        if mid_old == cover_id or "cover-image" in m.get("properties", "").split():
            attrs["properties"] = "cover-image"
            # Update cover meta content if id changed
            for cm in metadata.findall("o:meta", NS):
                if cm.get("name") == "cover":
                    cm.set("content", nid)
        ET.SubElement(new_manifest, "{" + O + "}item", attrs)

    # 5. Extra added resources (notes CSS + marker PNGs)
    for pref_id, full, mt in extra_manifest_items:
        if full in seen_full:
            continue
        seen_full.add(full)
        nid = alloc_id("wr-", pref_id)
        ET.SubElement(
            new_manifest,
            "{" + O + "}item",
            {"id": nid, "href": relative_href(book.opf_name, full), "media-type": mt},
        )

    opf.replace(old_manifest, new_manifest)

    old_spine = opf.find("o:spine", NS)
    new_spine = ET.Element("{" + O + "}spine", {"toc": ncx_id})
    for idref in spine_idrefs:
        ET.SubElement(new_spine, "{" + O + "}itemref", {"idref": idref})
    opf.replace(old_spine, new_spine)

    # Clean guide references pointing to missing/removed htmls or missing fragments
    guide = opf.find("o:guide", NS)
    if guide is not None:
        for ref in list(guide.findall("o:reference", NS)):
            res = resolve_href(book.opf_name, ref.get("href", ""))
            if not res or res[0] not in seen_full:
                guide.remove(ref)
                continue
            dest_file, frag = res
            if frag and dest_file in book.roots:
                if not book.roots[dest_file].xpath("//*[@id=$id]", id=frag):
                    ref.set("href", relative_href(book.opf_name, dest_file))
        if len(guide) == 0:
            opf.remove(guide)

    return new_uid


def write_epub_zip(output_path: Path, files: dict[str, bytes]) -> None:
    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing EPUB: {output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w") as zf:
        zf.writestr(
            "mimetype",
            b"application/epub+zip",
            compress_type=zipfile.ZIP_STORED,
        )
        for name in sorted(files):
            if name == "mimetype":
                continue
            assert not name.startswith("/") and "\\" not in name and ".." not in name.split("/"), name
            zf.writestr(name, files[name], compress_type=zipfile.ZIP_DEFLATED)


def scan_suspicious_chars(roots: dict[str, ET._Element], title: str) -> list[dict]:
    findings = []
    patterns = [
        ("替换符", re.compile("\ufffd")),
        ("私用区字符", re.compile("[\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd]")),
        ("缺字或占位符候选", re.compile("[\u25a1\u25af\u3013\ufffc]")),
        ("常见乱码串", re.compile("锟斤拷|烫烫烫|屯屯屯|Ã.|Â.|â€")),
    ]
    blocks = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th", "li"}
    for fname, root in roots.items():
        for el in root.iter():
            if not isinstance(el.tag, str) or ET.QName(el).localname not in blocks:
                continue
            if any(isinstance(c.tag, str) and ET.QName(c).localname in blocks for c in el.iterdescendants()):
                continue
            val = text_of(el)
            for kind, pat in patterns:
                for m in pat.finditer(val):
                    findings.append({
                        "book": title,
                        "file": fname,
                        "kind": kind,
                        "char": m.group(),
                        "codepoint": f"U+{ord(m.group()[0]):04X}" if len(m.group()) == 1 else None,
                        "context": normalized_text(val[max(0, m.start() - 25):m.end() + 35]),
                    })
    return findings


def sanitize_css_and_svgs(book: BookState) -> None:
    """Remove broken @font-face / placeholder URLs in CSS and external DTDs in SVGs."""
    all_files = set(book.files)

    def url_exists(css_path: str, raw_url: str) -> bool:
        u = raw_url.strip()
        if u.startswith(("data:", "http:", "https:")):
            return True
        if u.startswith(("file:", "res:")):
            return False
        res = resolve_href(css_path, u)
        return res is not None and res[0] in all_files

    for path in list(book.files):
        if path.endswith(".css"):
            txt = book.files[path].decode("utf-8", errors="replace")

            def _clean_font_face(m: re.Match[str]) -> str:
                block = m.group(0)
                urls = [u.group(2) for u in re.finditer(r'url\(\s*([\'"]?)(.*?)\1\s*\)', block)]
                if urls and not any(url_exists(path, u) for u in urls):
                    return ""
                return block

            txt = re.sub(r"@font-face\s*\{[^}]*\}", _clean_font_face, txt, flags=re.S)

            def _clean_decl(m: re.Match[str]) -> str:
                u = m.group(2)
                if not url_exists(path, u):
                    return ""
                return m.group(0)

            txt = re.sub(
                r'(?:background(?:-image)?|list-style-image)\s*:\s*url\(\s*([\'"]?)(.*?)\1\s*\)\s*;?',
                _clean_decl,
                txt,
            )
            book.files[path] = txt.encode("utf-8")
        elif path.endswith(".svg"):
            svg_txt = book.files[path].decode("utf-8", errors="replace")
            cleaned = re.sub(r"<!DOCTYPE\s+svg[^>]*>\s*", "", svg_txt, flags=re.S)
            if cleaned != svg_txt:
                book.files[path] = cleaned.encode("utf-8")


def update_html_toc_if_present(
    book: BookState,
    toc_html_file: str | None,
    toc_tree: list[TocNode],
    mode: str = "simple_list",
) -> None:
    """Optionally refresh an in-book HTML TOC page from the finalized TocNode tree."""
    if not toc_html_file or toc_html_file not in book.roots:
        return
    root = book.roots[toc_html_file]
    body = root.find("h:body", NS)
    if body is None:
        return
    if mode == "sgc":
        # Preserve outer wrapper if sgc-toc-title exists
        title_divs = body.xpath('.//h:div[@class="sgc-toc-title"]', namespaces=NS)
        remove_contents(body)
        if title_divs:
            body.append(title_divs[0])
        else:
            t = ET.SubElement(body, "{" + X + "}div", {"class": "sgc-toc-title"})
            t.text = "目录"
        for depth, node in iter_toc(toc_tree):
            d = ET.SubElement(body, "{" + X + "}div", {"class": f"sgc-toc-level-{min(3, depth)}"})
            a = ET.SubElement(d, "{" + X + "}a", {"href": relative_href(toc_html_file, node.file, node.frag or None)})
            a.text = node.label
    elif mode == "nested_ul":
        h1 = body.find("h:h1", NS)
        if h1 is None:
            h1 = body.find("h:p", NS)
        saved_h = deepcopy(h1) if h1 is not None else None
        remove_contents(body)
        if saved_h is not None:
            body.append(saved_h)
        def add_ul(parent: ET._Element, nodes: list[TocNode]):
            ul = ET.SubElement(parent, "{" + X + "}ul")
            for n in nodes:
                li = ET.SubElement(ul, "{" + X + "}li")
                a = ET.SubElement(li, "{" + X + "}a", {"href": relative_href(toc_html_file, n.file, n.frag or None)})
                a.text = n.label
                if n.children:
                    add_ul(li, n.children)
        add_ul(body, toc_tree)
