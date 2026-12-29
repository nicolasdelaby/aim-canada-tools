"""Stage 1 — PDF to neutral blocks.

The only stage that reads the PDF. It follows the PDF's own tag structure
(headings, paragraphs, lists, tables, figures), in the order the tags give,
and writes for one part and one language an ordered list of blocks to
build/<lang>/<PART>.json.

No text is rewritten here. The only changes are typographic and listed in
`normalize()`.

Usage: extract.py <lang> <PART>
"""
from __future__ import annotations

import os
import json
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber
from pdfminer.pdftypes import PDFObjRef, resolve1
from pdfminer.psparser import PSLiteral
from pdfminer.utils import decode_text

ROOT = Path(__file__).resolve().parents[2]
# Where the source files are read and the results written: this repository by
# default, or another folder (a private copy of the results, for instance).
DATA = Path(os.environ.get("AIM_CANADA_DATA", ROOT)).resolve()
CONFIG = tomllib.loads((ROOT / "aim" / "aim.toml").read_text(encoding="utf-8"))

HEADINGS = {"H1", "H2", "H3", "H4", "H5", "H6"}
INLINE = {"Span", "Link", "Reference", "Lbl", "Em", "Strong", "Quote", "Code", "Annot"}
PART_TITLE = re.compile(r"^(?:<Part>)?\s*([A-Z]{3})\s*[—–-]")
BR = "\u2028"  # forced line break inside a paragraph, rendered later
Key = tuple[int, int]  # (page number, marked-content id): ids restart on each page


def normalize(text: str) -> str:
    """Typographic normalisation, the only change made to the text.

    No-break spaces become spaces, the no-break hyphen becomes a hyphen and
    hair/zero-width spaces are dropped, so that plain text search works.
    """
    text = text.replace("\x00", "")
    text = text.replace("\u00a0", " ").replace("\u202f", " ").replace("\u2011", "-")
    text = text.replace("\u200a", "").replace("\u200b", "").replace("\ufeff", "")
    return text


def escape(text: str) -> str:
    return re.sub(r"([\\*`<>\[\]])", r"\\\1", text)


def style_of(fontname: str) -> tuple[bool, bool]:
    name = fontname.split("+")[-1]
    return ("Bold" in name, "Italic" in name or "Oblique" in name)


# ---- the tag tree, read from the PDF objects --------------------------------

@dataclass
class Node:
    type: str
    kids: list = field(default_factory=list)  # Key or Node, in the order of the PDF
    attributes: dict = field(default_factory=dict)
    alt: str | None = None
    actual: str | None = None
    title: str | None = None

    def keys(self):
        for kid in self.kids:
            if isinstance(kid, Node):
                yield from kid.keys()
            else:
                yield kid

    def has_blocks(self) -> bool:
        return any(isinstance(k, Node) and k.type not in INLINE for k in self.kids)


def text_of(value) -> str | None:
    value = resolve1(value)
    if value is None:
        return None
    return decode_text(value) if isinstance(value, bytes) else str(value)


def name_of(value) -> str:
    value = resolve1(value)
    return value.name if isinstance(value, PSLiteral) else str(value)


class TagTree:
    def __init__(self, pdf):
        self.page_number = {page.page_obj.pageid: page.page_number for page in pdf.pages}
        root = resolve1(pdf.doc.catalog["StructTreeRoot"])
        self.roles = {key: name_of(value) for key, value in resolve1(root.get("RoleMap", {})).items()}
        self.parts = [self.node(kid, None) for kid in self.listing(root.get("K"))]
        # The document element holds the parts.
        while len(self.parts) == 1 and self.parts[0].type in ("Document", "Root"):
            self.parts = [k for k in self.parts[0].kids if isinstance(k, Node)]

    @staticmethod
    def listing(value) -> list:
        value = resolve1(value)
        if value is None:
            return []
        return value if isinstance(value, list) else [value]

    def page_of(self, ref, default: int | None) -> int | None:
        if isinstance(ref, PDFObjRef):
            return self.page_number.get(ref.objid, default)
        return default

    def node(self, ref, page: int | None) -> Node:
        obj = resolve1(ref)
        kind = name_of(obj.get("S"))
        kind = self.roles.get(kind, kind)
        page = self.page_of(obj.get("Pg"), page)
        attributes: dict = {}
        for entry in self.listing(obj.get("A")):
            entry = resolve1(entry)
            if isinstance(entry, dict):
                for key, value in entry.items():
                    value = resolve1(value)
                    if isinstance(value, list):
                        value = [resolve1(v) for v in value]
                    attributes[key] = name_of(value) if isinstance(value, PSLiteral) else value
        node = Node(kind, [], attributes, text_of(obj.get("Alt")), text_of(obj.get("ActualText")),
                    text_of(obj.get("T")))
        for kid in self.listing(obj.get("K")):
            resolved = resolve1(kid)
            if isinstance(resolved, int):
                if page is not None:
                    node.kids.append((page, resolved))
            elif isinstance(resolved, dict):
                kid_type = name_of(resolved.get("Type")) if resolved.get("Type") is not None else None
                if kid_type == "MCR":
                    kid_page = self.page_of(resolved.get("Pg"), page)
                    if kid_page is not None:
                        node.kids.append((kid_page, int(resolve1(resolved["MCID"]))))
                elif kid_type == "OBJR":
                    continue
                else:
                    node.kids.append(self.node(kid, page))
        return node


# ---- one part ---------------------------------------------------------------

class Part:
    def __init__(self, pdf, element: Node, lang: str):
        self.pdf = pdf
        self.element = element
        self.lang = lang
        self.runs: dict[Key, list[tuple[str, bool, bool]]] = {}
        self.unmarked: list[dict] = []
        self.blocks: list[dict] = []
        self.used: set[Key] = set()
        self.ink: dict[int, list[tuple[float, float, Key]]] = {}  # tagged characters: centre and id
        self.heights: dict[int, float] = {}
        self.referenced: set[Key] = set(element.keys())
        pages = sorted({page for page, _ in self.referenced})
        self.pages = (pages[0], pages[-1])
        for number in range(pages[0], pages[-1] + 1):
            self._read_page(number)

    # ---- characters -----------------------------------------------------

    def _read_page(self, number: int) -> None:
        page = self.pdf.pages[number - 1]
        self.heights[number] = float(page.height)
        ink = self.ink.setdefault(number, [])
        last: Key | None = None
        resume: Key | None = None  # id to return to after a nested span without id
        pending: list[tuple[str, bool, bool]] = []
        stray: dict | None = None
        adopted: dict | None = None
        previous = None
        self._last_gap = None
        self._token = ""
        chars = page.chars
        for index, ch in enumerate(chars):
            mcid, tag = ch.get("mcid"), ch.get("tag")
            key: Key | None = (number, mcid) if mcid is not None else None
            piece = (ch["text"], *style_of(ch["fontname"]))
            if key is None and tag not in (None, "Artifact", "PlacedPDF") and not ch["text"].strip() \
                    and index + 1 < len(chars) and ch.get("upright", True):
                # A space the next character is printed over: an invisible
                # break opportunity inside a word, not a space.
                following = chars[index + 1]
                same_line = abs(following["top"] - ch["top"]) < 0.5 * ch["size"]
                if same_line and following["x0"] < ch["x0"] + 0.3 * (ch["x1"] - ch["x0"]):
                    if last is not None:
                        resume = last
                    continue
            if key is not None and key not in self.referenced:
                # Text with an id that the tag tree never mentions (a
                # continuation line left out of the tags): it carries on
                # the text just before it.
                if adopted is None or adopted["key"] != key:
                    adopted = {"page": number, "tag": "adopted", "text": "", "key": key}
                    self.unmarked.append(adopted)
                adopted["text"] += ch["text"]
                key = last
                if key is None:
                    pending.append(piece)
                    continue
                tag = "P"
            gap_space = self._needs_space(previous, ch)
            if tag != "Artifact":
                previous = ch
                self._token = "" if gap_space or not ch["text"].strip() else self._token
                self._token += ch["text"].strip()
            if key is None and tag is None and resume is not None:
                # The library forgets the enclosing id once a nested span
                # closes: the text that follows still belongs to it.
                key = resume
            if key is not None:
                if ch["text"].strip():
                    ink.append(((ch["x0"] + ch["x1"]) / 2, (ch["top"] + ch["bottom"]) / 2, key))
                run = self.runs.setdefault(key, [])
                if pending:
                    run.extend(pending)
                    pending = []
                if gap_space:
                    run.append((" ", False, False))
                run.append(piece)
                last = key
                if tag is not None:
                    resume = None
                stray = None
            elif tag not in (None, "Artifact", "PlacedPDF"):
                # Marked content without an id (tabs, special hyphens and
                # spaces): it belongs to the text around it.
                if last is not None:
                    self.runs[last].append(piece)
                    resume = last
                else:
                    pending.append(piece)
                stray = None
            else:
                # Page headers, footers and text outside the tag structure.
                resume = None
                last = None if tag == "Artifact" else last
                if stray is not None and stray["tag"] == tag:
                    stray["text"] += ch["text"]
                else:
                    stray = {"page": number, "tag": tag, "text": ch["text"]}
                    self.unmarked.append(stray)
        page.flush_cache()

    def _needs_space(self, previous, ch) -> bool:
        """True when two characters are apart on the page but no space
        character separates them in the PDF (new line, positioned text)."""
        if previous is None or not ch["text"].strip() or not previous["text"].strip() \
                or not ch.get("upright", True) or not previous.get("upright", True):
            self._last_gap = None
            return False
        size = max(ch["size"], previous["size"])
        gap = ch["x0"] - previous["x1"]
        drop = abs(ch["top"] - previous["top"])
        new_line = gap < -2 * size or (drop > 0.8 * size and abs(gap) > 0.5 * size)
        last_gap, self._last_gap = self._last_gap, (None if new_line else gap)
        if new_line:
            # An address cut at the end of a line carries on without a space.
            address = "://" in self._token or self._token.lstrip("<(").startswith("www.") or "@" in self._token
            return previous["text"][-1] not in "-\u2011/" and not address
        # Letter-spaced text has wide gaps between all its letters: a gap
        # only counts when it stands out from the one before it.
        return gap > 0.25 * size and (last_gap is None or gap > 2.5 * abs(last_gap) + 0.1 * size)

    # ---- inline text ----------------------------------------------------

    def pieces(self, items: list) -> list[tuple[str, bool, bool]]:
        out: list[tuple[str, bool, bool]] = []
        for item in items:
            if isinstance(item, Node):
                if item.actual is not None:
                    actual = item.actual.replace("\x00", "").replace("\r", "\n").replace("\n", BR)
                    out.append((actual, False, False))
                    # The replacement text stands for one glyph (a line
                    # break, a tab). The library also files under the same
                    # id the text that follows it: keep that text.
                    rest = [piece for key in item.keys() for piece in self.runs.get(key, [])]
                    self.used.update(item.keys())
                    if actual.strip(" " + BR):
                        if "".join(p[0] for p in rest).strip() not in ("", actual.strip()):
                            self.unmarked.append({"page": next(iter(item.keys()), (0, 0))[0], "tag": "replaced",
                                                  "text": actual + " <- " + "".join(p[0] for p in rest)})
                    else:
                        while rest and not rest[0][0].strip():
                            rest.pop(0)
                        out.extend(rest)
                else:
                    out.extend(self.pieces(item.kids))
            else:
                self.used.add(item)
                out.extend(self.runs.get(item, []))
        return out

    @staticmethod
    def to_text(pieces: list[tuple[str, bool, bool]], styled: bool) -> str:
        # A word takes the style of most of its characters: the PDF now
        # and then starts an italic one letter early or late.
        words: list[list] = []  # [text, votes, is_space]
        for text, bold, italic in pieces:
            style = (bold, italic) if styled else (False, False)
            for char in text:
                space = char in " \u00a0" + BR
                if not words or words[-1][2] != space:
                    words.append(["", {}, space])
                words[-1][0] += char
                words[-1][1][style] = words[-1][1].get(style, 0) + 1
        merged: list[list] = []
        for text, votes, space in words:
            style = max(votes, key=votes.get)
            if space and merged:
                merged[-1][0] += text
            elif merged and merged[-1][1] == style:
                merged[-1][0] += text
            else:
                merged.append([text, style if not space else (False, False)])
        out = []
        for text, (bold, italic) in merged:
            text = escape(normalize(text))
            mark = ("**" if bold else "") + ("*" if italic else "")
            core = text.strip(" " + BR)
            if mark and core:
                lead = text[: len(text) - len(text.lstrip(" " + BR))]
                trail = text[len(text.rstrip(" " + BR)):]
                text = f"{lead}{mark}{core}{mark[::-1]}{trail}"
            out.append(text)
        text = "".join(out)
        text = re.sub(r" *" + BR + r" *", BR, text)
        text = re.sub(r"[ \t]+", " ", text).strip(" " + BR)
        return text

    # ---- blocks -----------------------------------------------------------

    @staticmethod
    def span(items: list) -> tuple[int | None, int | None]:
        pages = []
        for item in items:
            if isinstance(item, Node):
                pages.extend(page for page, _ in item.keys())
            else:
                pages.append(item[0])
        return (min(pages), max(pages)) if pages else (None, None)

    def emit(self, block: dict, sink: list | None, source: list, fallback: int | None = None) -> None:
        first, last = self.span(source)
        block["page"] = first or fallback
        block["page_end"] = last or fallback
        (self.blocks if sink is None else sink).append(block)

    def walk(self, el: Node, depth: int, sink: list | None = None, plain: bool = False,
             page: int | None = None) -> None:
        kind = el.type
        page = self.span([el])[0] or page
        if kind in HEADINGS:
            text = self.to_text(self.pieces([el]), styled=False)
            match = re.match(r"^(\d+(?:\.\d+)*)\s+(.*)$", text)
            self.emit({"type": "heading", "tag": kind, "number": match.group(1) if match else None,
                       "title": match.group(2) if match else text}, sink, [el], page)
        elif kind == "L":
            for item in el.kids:
                if not isinstance(item, Node) or item.type != "LI":
                    if isinstance(item, Node):
                        self.walk(item, depth, sink, plain, page)
                    continue
                labels = [k for k in item.kids if isinstance(k, Node) and k.type == "Lbl"]
                rest = [k for k in item.kids if not (isinstance(k, Node) and k.type == "Lbl")]
                label = self.to_text(self.pieces(labels), styled=False)
                self.container(rest, depth, sink, plain, label, self.span([item])[0] or page, labels)
        elif kind == "Table":
            self.table(el, depth, sink, page)
        elif kind == "Figure":
            box = el.attributes.get("BBox")
            box = self.tighten([float(v) for v in box], page, set(el.keys())) if box and page else None
            alt = re.sub(r"\s+", " ", normalize(el.alt or "")).strip()
            self.emit({"type": "figure", "alt": alt,
                       "bbox": box, "depth": depth}, sink, [el], page)
        elif kind == "Caption":
            text = self.to_text(self.pieces([el]), styled=False)
            if text:
                self.emit({"type": "caption", "text": text, "depth": depth}, sink, [el], page)
        else:
            self.container(el.kids, depth, sink, plain or kind == "TH", None, page, [])

    def report_unused(self) -> None:
        """Text that carries an id but that no block used: text inside
        figures, and anything the tag tree does not reach."""
        figure_keys: set[Key] = set()

        def scan(node: Node, inside: bool) -> None:
            inside = inside or node.type == "Figure"
            for kid in node.kids:
                if isinstance(kid, Node):
                    scan(kid, inside)
                elif inside:
                    figure_keys.add(kid)

        scan(self.element, False)
        for key in sorted(set(self.runs) - self.used):
            text = "".join(piece[0] for piece in self.runs[key]).strip()
            if text:
                self.unmarked.append({"page": key[0], "tag": "figure text" if key in figure_keys else "unused id",
                                      "text": text})

    def tighten(self, box: list[float], page: int, own: set) -> list[float]:
        """The box the PDF declares for a figure is often wider than the
        figure and runs over the text beside it. Pull the sides in until no
        text of another element is left inside, losing as little as possible."""
        height = self.heights[page]
        x0, x1, top, bottom = box[0], box[2], height - box[3], height - box[1]
        others = [(x, y) for x, y, key in self.ink.get(page, []) if key not in own]
        for _ in range(12):
            inside = [(x, y) for x, y in others if x0 < x < x1 and top < y < bottom]
            if not inside:
                break
            options = [
                (max(x for x, _ in inside) + 3, x1, top, bottom),   # pull the left side in
                (x0, min(x for x, _ in inside) - 3, top, bottom),   # the right side
                (x0, x1, max(y for _, y in inside) + 5, bottom),    # the top
                (x0, x1, top, min(y for _, y in inside) - 5),       # the bottom
            ]
            x0, x1, top, bottom = max(options, key=lambda o: max(o[1] - o[0], 0) * max(o[3] - o[2], 0))
        return [round(x0, 2), round(height - bottom, 2), round(x1, 2), round(height - top, 2)]

    def container(self, kids: list, depth: int, sink, plain: bool, label: str | None,
                  page: int | None, label_source: list) -> None:
        """Text and nested blocks of one element, in the order of the PDF."""
        buffer: list = []
        state = {"label": label, "first": True}
        inner_depth = depth + 1 if label is not None else depth

        def label_pending() -> bool:
            return state["label"] is not None and state["first"]

        def flush() -> None:
            text = self.to_text(self.pieces(buffer), styled=not plain) if buffer else ""
            source = list(buffer)
            buffer.clear()
            if label_pending():
                self.emit({"type": "item", "label": state["label"], "text": text, "depth": depth},
                          sink, label_source + source, page)
            elif text:
                self.emit({"type": "para", "text": text, "depth": inner_depth}, sink, source, page)
            state["first"] = False

        for item in kids:
            if not isinstance(item, Node) or item.type in INLINE:
                buffer.append(item)
            elif item.type == "P" and not item.has_blocks():
                # A paragraph closes the text before it. The first paragraph
                # of a list item that has no direct text is the item's text.
                if buffer:
                    flush()
                buffer.append(item)
                flush()
            elif item.type == "LBody":
                if not item.has_blocks():
                    buffer.append(item)
                    continue
                if buffer:
                    flush()
                if label_pending():
                    state["first"] = False
                    self.container(item.kids, depth, sink, plain, state["label"],
                                   self.span([item])[0] or page, label_source)
                else:
                    self.container(item.kids, inner_depth, sink, plain, None, page, [])
            else:
                if buffer or label_pending():
                    flush()
                self.walk(item, inner_depth, sink, plain, page)
        if buffer or label_pending():
            flush()

    def table(self, el: Node, depth: int, sink, page: int | None) -> None:
        rows: list[dict] = []
        after: list[Node] = []

        def collect(node: Node) -> None:
            for child in node.kids:
                if not isinstance(child, Node):
                    continue
                if child.type == "TR":
                    cells = []
                    for cell in child.kids:
                        if not isinstance(cell, Node) or cell.type not in ("TH", "TD"):
                            continue
                        inner: list[dict] = []
                        self.container(cell.kids, 0, inner, cell.type == "TH", None, page, [])
                        cells.append({"header": cell.type == "TH", "blocks": inner,
                                      "colspan": int(cell.attributes.get("ColSpan", 1)),
                                      "rowspan": int(cell.attributes.get("RowSpan", 1))})
                    rows.append({"head": node.type == "THead", "cells": cells})
                elif child.type in ("THead", "TBody", "TFoot"):
                    collect(child)
                elif child.type == "Caption":
                    self.walk(child, depth, sink, page=page)
                else:
                    after.append(child)  # notes attached to the table

        collect(el)
        self.emit({"type": "table", "rows": rows, "depth": depth}, sink, [el], page)
        for node in after:
            self.walk(node, depth, sink, page=page)


BODY = (40.0, 26.0, 573.0, 748.0)  # page body in PDF points: no header, footer or margin tab


def separate_figures(blocks: list[dict]) -> None:
    """Keep each figure box inside the page body, and when two boxes of a
    page overlap, share the overlap between them along its narrow side."""
    by_page: dict[int, list[dict]] = {}

    def visit(items: list[dict]) -> None:
        for block in items:
            if block["type"] == "figure" and block.get("bbox"):
                by_page.setdefault(block["page"], []).append(block)
            elif block["type"] == "table":
                for row in block["rows"]:
                    for cell in row["cells"]:
                        visit(cell["blocks"])

    visit(blocks)
    for figures in by_page.values():
        for figure in figures:
            box = figure["bbox"]
            figure["bbox"] = [max(box[0], BODY[0]), max(box[1], BODY[1]), min(box[2], BODY[2]), min(box[3], BODY[3])]
        for i, first in enumerate(figures):
            for second in figures[i + 1:]:
                a, b = first["bbox"], second["bbox"]
                wide = min(a[2], b[2]) - max(a[0], b[0])
                tall = min(a[3], b[3]) - max(a[1], b[1])
                if wide <= 0 or tall <= 0:
                    continue
                if wide <= tall:
                    middle = (max(a[0], b[0]) + min(a[2], b[2])) / 2
                    left, right = (a, b) if a[0] <= b[0] else (b, a)
                    left[2], right[0] = middle, middle
                else:
                    middle = (max(a[1], b[1]) + min(a[3], b[3])) / 2
                    low, high = (a, b) if a[1] <= b[1] else (b, a)
                    low[3], high[1] = middle, middle


def open_source(lang: str):
    """The PDF of one language and its tag tree, read once for all parts."""
    pdf = pdfplumber.open(DATA / CONFIG["lang"][lang]["pdf"])
    return pdf, TagTree(pdf)


def extract(lang: str, part_code: str, source=None) -> dict:
    cfg = CONFIG["lang"][lang]
    alias = cfg.get("part_alias", {})
    pdf, tree = source or open_source(lang)
    for element in tree.parts:
        match = PART_TITLE.match(normalize(element.title or ""))
        if match and alias.get(match.group(1), match.group(1)) == part_code:
            part = Part(pdf, element, lang)
            part.walk(element, 0)
            separate_figures(part.blocks)
            part.report_unused()
            for entry in part.unmarked:
                entry.pop("key", None)
            return {"part": part_code, "local_code": match.group(1), "lang": lang,
                    "title": normalize(element.title or "").replace("<Part>", "").strip(), "pages": part.pages,
                    "blocks": part.blocks, "unmarked": part.unmarked}
    raise ValueError(f"part {part_code} not found in the {lang} PDF")


def save(lang: str, part_code: str, source=None) -> None:
    data = extract(lang, part_code, source)
    out = DATA / "build" / "aim" / lang / f"{part_code}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    kinds: dict[str, int] = {}
    for block in data["blocks"]:
        kinds[block["type"]] = kinds.get(block["type"], 0) + 1
    print(f"{lang} {part_code}: pages {data['pages'][0]}-{data['pages'][1]}, {kinds}")


def main() -> None:
    save(sys.argv[1], sys.argv[2])


if __name__ == "__main__":
    main()
