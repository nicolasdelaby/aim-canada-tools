"""Stage 4 — proof of fidelity.

Compares the Markdown files of one part with an independent reading of the
PDF (poppler's pdftotext and the PDF bookmarks), never with the output of
extract.py. Three checks run here:

1. text       every word of each file is on the PDF pages the file claims,
              and in the same order (order is measured, see the report);
              every word of the PDF pages is in some file.
2. numbers    every number of the PDF pages is in the Markdown, same count.
3. structure  every bookmark number has its file or heading, and inversely.

The fourth check (tables and figures, by eye against the page image) is not
done by this script.

Usage: check.py <lang> <PART>
"""
from __future__ import annotations

import os
import difflib
import html
import json
import re
import subprocess
import sys
import tomllib
import unicodedata
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Where the source files are read and the results written: this repository by
# default, or another folder (a private copy of the results, for instance).
DATA = Path(os.environ.get("AIM_CANADA_DATA", ROOT)).resolve()
CONFIG = tomllib.loads((ROOT / "aim" / "aim.toml").read_text(encoding="utf-8"))

# Body of the page, in points: leaves out the header, the footer and the
# part tab printed in the outer margin.
CROP = ["-x", "40", "-y", "44", "-W", "533", "-H", "722"]
TOKEN = re.compile(r"\d+(?:[.,]\d+)*|[^\W\d_]+")
PART_TITLE = re.compile(r"^(?:<Part>)?\s*([A-Z]{3})\s*[—–-]")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\u2011", "-").replace("\u200a", "").replace("\u200b", "").replace("\u00ad", "")
    return text


def tokens(text: str) -> list[str]:
    return TOKEN.findall(normalize(text))


def is_number(token: str) -> bool:
    return token[0].isdigit()


# ---- the PDF, read independently ---------------------------------------------

def pdf_pages(pdf: Path, first: int, last: int, layout: bool) -> dict[int, list[str]]:
    """Words of each page. With `layout`, words cut at a line end stay as
    printed (used to count); without it, columns are read one after the
    other (used to compare the order)."""
    mode = ["-layout"] if layout else []
    out = subprocess.run(["pdftotext", *mode, "-f", str(first), "-l", str(last), *CROP, str(pdf), "-"],
                         capture_output=True, text=True, check=True).stdout
    pages = out.split("\f")
    return {first + i: tokens(page) for i, page in enumerate(pages[: last - first + 1])}


def pdf_words(pdf: Path, first: int, last: int, figures: dict[int, list[list[float]]]) -> tuple[dict, dict]:
    """Words of each page with their position, split into the words of the
    body and the words printed inside a figure (left to the visual check)."""
    out = subprocess.run(["pdftotext", "-bbox", "-f", str(first), "-l", str(last), str(pdf), "-"],
                         capture_output=True, text=True, check=True).stdout
    body: dict[int, list[str]] = {}
    drawn: dict[int, list[str]] = {}
    x0, y0, width, height = (float(CROP[i]) for i in (1, 3, 5, 7))
    for offset, page in enumerate(out.split("<page ")[1:]):
        number = first + offset
        page_height = float(re.search(r'height="([\d.]+)"', page).group(1))
        body[number], drawn[number] = [], []
        for xa, ya, xb, yb, word in re.findall(
                r'<word xMin="([\d.-]+)" yMin="([\d.-]+)" xMax="([\d.-]+)" yMax="([\d.-]+)">(.*?)</word>', page):
            cx, cy = (float(xa) + float(xb)) / 2, (float(ya) + float(yb)) / 2
            if not (x0 <= cx <= x0 + width and y0 <= cy <= y0 + height):
                continue  # header, footer, margin tab
            inside = any(bx0 - 2 <= cx <= bx1 + 2 and page_height - by1 - 2 <= cy <= page_height - by0 + 2
                         for bx0, by0, bx1, by1 in figures.get(number, []))
            (drawn if inside else body)[number].extend(tokens(html.unescape(word)))
    return body, drawn


def reconcile(missing: Counter, extra: Counter) -> Counter:
    """pdftotext and the tags sometimes cut the same letters differently
    ("1 1/4" read "11/4", "workload" read "work load", "W I N N I PEG").
    Pair a word of one side with the pieces that spell it on the other."""
    paired: Counter = Counter()

    def pieces_of(word: str, pool: Counter) -> list[str] | None:
        # Depth-first search for pieces of the pool that spell the word.
        def search(rest: str, used: Counter, depth: int) -> list[str] | None:
            if not rest:
                return [] if depth > 1 else None
            for cut in range(len(rest), 0, -1):
                piece = rest[:cut]
                if piece == word or pool[piece] - used[piece] <= 0:
                    continue
                used[piece] += 1
                found = search(rest[cut:], used, depth + 1)
                if found is not None:
                    return [piece] + found
                used[piece] -= 1
            return None
        return search(word, Counter(), 0)

    for one, two in ((missing, extra), (extra, missing)):
        for word in sorted(one, key=len, reverse=True):
            while one[word] > 0:
                found = pieces_of(word, two)
                if not found:
                    break
                one[word] -= 1
                for piece in found:
                    two[piece] -= 1
                paired["+".join(found)] += 1
    for counter in (missing, extra):
        for word in [w for w, c in counter.items() if c <= 0]:
            del counter[word]
    return paired


def outline(pdf: Path, alias: dict[str, str]) -> dict[str, list[tuple[str, str, int]]]:
    """Bookmarks by part: (number, title, page)."""
    tmp = DATA / "build" / "aim" / "outline"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["pdftohtml", "-xml", "-i", "-q", "-f", "1", "-l", "1", str(pdf), str(tmp)],
                   capture_output=True, check=True)
    xml = tmp.with_suffix(".xml").read_text(encoding="utf-8", errors="replace")
    xml = xml[xml.find("<outline>"):]
    depth, part, parts = 0, None, {}
    for match in re.finditer(r'<outline>|</outline>|<item page="(\d+)">(.*?)</item>', xml):
        token = match.group(0)
        if token == "<outline>":
            depth += 1
        elif token == "</outline>":
            depth -= 1
        else:
            title = normalize(html.unescape(match.group(2))).replace("\u00a0", " ").strip()
            if depth == 1:
                found = PART_TITLE.match(title)
                part = alias.get(found.group(1), found.group(1)) if found else None
            elif part:
                found = re.match(r"\s*(\d+(?:\.\d+)*)\s+(.*)", title)
                if found:
                    parts.setdefault(part, []).append((found.group(1), found.group(2), int(match.group(1))))
                else:
                    parts.setdefault(part, []).append(("?", title, int(match.group(1))))
    return parts


# ---- the Markdown ------------------------------------------------------------

def read_markdown(path: Path, part: str) -> dict:
    raw = path.read_text(encoding="utf-8")
    _, front, body = raw.split("---\n", 2)
    meta = dict(re.findall(r'^(\w+): "(.*)"$', front, flags=re.M))
    lines = body.split("\n")
    kept, table, headings = [], [], []
    in_listing = False
    notice_seen = False
    for line in lines:
        if line.startswith("> ") and not notice_seen:
            notice_seen = True
            continue  # the notice
        if line.strip() == "---":
            in_listing = True  # the list of sections added to chapter files
            continue
        if in_listing:
            continue
        found = re.match(r"^(#+) (.*)$", line)
        if found:
            title = found.group(2)
            if found.group(1) == "#":
                title = title[len(part) + 1:] if title.startswith(part + " ") else title
            number = re.match(r"(\d+(?:\.\d+)*)\s+(.*)", title)
            if number:
                headings.append((number.group(1), number.group(2)))
            line = title
        is_table = line.lstrip().startswith(("|", "<table", "<tr", "</table"))
        line = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", line)       # images and their alt text
        line = re.sub(r'<img [^>]*>', " ", line)
        line = re.sub(r"^\s*\|(---\|)+\s*$", " ", line)
        line = re.sub(r"\\([\\*`<>\[\]|])", lambda m: "\x00" + str(ord(m.group(1))) + "\x01", line)  # escaped characters
        line = re.sub(r"<[^>]+>", " ", line)                      # html tags
        line = html.unescape(line)
        line = re.sub(r"[*`|]", " ", line)
        line = re.sub(r"\x00(\d+)\x01", lambda m: chr(int(m.group(1))), line)
        line = re.sub(r"^\s*- ", " ", line)
        (table if is_table else kept).append(line)
    return {"meta": meta, "text": tokens("\n".join(kept)), "tables": tokens("\n".join(table)), "headings": headings}


def page_range(meta: dict) -> tuple[int, int]:
    first, _, last = meta["source_pages"].partition("-")
    return int(first), int(last or first)


# ---- the checks --------------------------------------------------------------

def check(lang: str, part: str) -> int:
    cfg = CONFIG["lang"][lang]
    pdf = DATA / cfg["pdf"]
    folder = DATA / "aim" / lang / part
    files = sorted(p for p in folder.glob(f"{part}-*.md"))
    docs = {p.name: read_markdown(p, part) for p in files}
    readme = read_markdown(folder / "README.md", part)
    first, last = page_range(readme["meta"])
    build = json.loads((DATA / "build" / "aim" / lang / f"{part}.json").read_text(encoding="utf-8"))
    figures: dict[int, list[list[float]]] = {}
    for block in build["blocks"]:
        if block["type"] == "figure" and block.get("bbox"):
            figures.setdefault(block["page"], []).append(block["bbox"])
    # The figure boxes are the only thing taken from extract.py: they tell
    # which words of the page are drawn inside a figure.
    pages, drawn = pdf_words(pdf, first, last, figures)
    flowed = pdf_pages(pdf, first, last, layout=False)
    problems = 0
    print(f"# Fidelity report — {lang} {part} — edition {CONFIG['edition']}")
    print(f"\nPDF pages {first}-{last}, {len(files)} files.\n")

    # 1. text ------------------------------------------------------------------
    print("## 1. Text\n")
    absent_total, order_rows, md_all = 0, [], Counter()
    split_reads: Counter = Counter()
    for name, doc in docs.items():
        a, b = page_range(doc["meta"])
        reference = [t for n in range(a, b + 1) for t in pages.get(n, [])]
        available = Counter(reference) + Counter(t for n in range(a, b + 1) for t in drawn.get(n, []))
        mine = doc["text"] + doc["tables"]
        md_all.update(mine)
        absent = Counter(mine) - available
        # pdftotext sometimes reads one word as two in tightly justified
        # lines ("f light"), or two as one: accept a word that matches two
        # neighbouring words of the page, or whose halves are both there.
        joined = Counter(x + y for x, y in zip(reference, reference[1:]))
        glued = Counter(reference)
        for word in list(absent):
            if joined[word] >= absent[word]:
                split_reads[word] += absent.pop(word)
        pairs = Counter(x + y for x, y in zip(mine, mine[1:]))
        for word in list(absent):
            partners = [w for w in absent if w != word and (glued[word + w] or glued[w + word])]
            if partners and (pairs[word + partners[0]] or pairs[partners[0] + word]):
                split_reads[word] += absent.pop(word)
        if absent:
            absent_total += sum(absent.values())
            print(f"- {name}: words not found on PDF pages {a}-{b}: {dict(absent)}")
        if doc["text"]:
            reference = [t for n in range(a, b + 1) for t in flowed.get(n, [])]
            matcher = difflib.SequenceMatcher(None, doc["text"], reference, autojunk=False)
            in_order = sum(block.size for block in matcher.get_matching_blocks())
            order_rows.append((in_order / len(doc["text"]), name, len(doc["text"]) - in_order, len(doc["text"])))
    md_all.update(readme["text"] + readme["tables"])  # the title of the part and what precedes chapter 1
    words = sum(md_all.values())
    print(f"\nWords in the Markdown: {words}. Words not found on their PDF pages: **{absent_total}**.")
    print(f"\nWords that pdftotext reads split or joined differently (same letters, same place): "
          f"{sum(split_reads.values())} — {dict(split_reads.most_common(40))}")
    problems += absent_total
    order_rows.sort()
    matched = sum(total - out for _, _, out, total in order_rows)
    total = sum(total for *_, total in order_rows)
    print(f"\nOrder (running text, tables left out): {matched}/{total} words follow the order read by pdftotext "
          f"({100 * matched / total:.2f} %). pdftotext reads list labels and columns in a slightly different "
          "order, so this is an indicator, not a pass/fail. Lowest files:\n")
    for ratio, name, out, size in order_rows[:8]:
        print(f"- {name}: {100 * ratio:.1f} % ({out} of {size} words out of sequence)")

    pdf_all = Counter(t for page in pages.values() for t in page)
    missing = pdf_all - md_all
    extra = md_all - pdf_all
    paired = reconcile(missing, extra)
    drawn_all = Counter(t for page in drawn.values() for t in page)
    in_figure_areas = extra & drawn_all
    extra = extra - drawn_all
    in_figures = sum(len(v) for v in drawn.values())
    print(f"\nWhole part, word counts. Words of the PDF pages (figures left out): {sum(pdf_all.values())}. "
          f"In no file: **{sum(missing.values())}**. In the files beyond the PDF count: **{sum(extra.values())}**. "
          f"Same letters cut differently by pdftotext: {sum(paired.values())}.")
    if missing:
        print(f"\nIn no file: {dict(sorted(missing.items()))}")
    if extra:
        print(f"\nBeyond the PDF count: {dict(sorted(extra.items()))}")
    if paired:
        print(f"\nCut differently: {dict(paired.most_common(60))}")
    print(f"\nWords printed inside figure areas, not compared (visual check): {in_figures}. "
          f"Of the Markdown words, {sum(in_figure_areas.values())} match text that sits inside a figure area.")
    problems += sum(v for w, v in missing.items() if not is_number(w)) + sum(v for w, v in extra.items() if not is_number(w))

    # 2. numbers ---------------------------------------------------------------
    print("\n## 2. Numbers\n")
    pdf_numbers = sum(c for t, c in pdf_all.items() if is_number(t))
    lost = {t: c for t, c in missing.items() if is_number(t)}
    added = {t: c for t, c in extra.items() if is_number(t)}
    print(f"Numbers on the PDF pages (figures left out): {pdf_numbers}. "
          f"Missing from the Markdown: **{sum(lost.values())}**. Beyond the PDF count: **{sum(added.values())}**.")
    if lost:
        print(f"\nMissing: {dict(sorted(lost.items()))}")
    if added:
        print(f"\nBeyond: {dict(sorted(added.items()))}")
    problems += sum(lost.values()) + sum(added.values())

    # 3. structure -------------------------------------------------------------
    print("\n## 3. Structure\n")
    marks = outline(pdf, cfg.get("part_alias", {})).get(part, [])
    expected = {number: title for number, title, _ in marks}
    found = {}
    for name, doc in docs.items():
        for number, title in doc["headings"]:
            found[number] = (title, name)
    file_numbers = {doc["meta"]["number"] for doc in docs.values()}
    wanted_files = {n for n in expected if n.count(".") == 1}
    print(f"Bookmarks: {len(expected)}. Numbered headings in the Markdown: {len(found)}. "
          f"Files: {len(file_numbers)}, expected from the bookmarks: {len(wanted_files)}.")
    issues = []
    for number in sorted(wanted_files - file_numbers):
        issues.append(f"bookmark {number} «{expected[number]}» has no file")
    for number in sorted(file_numbers - wanted_files):
        issues.append(f"file {number} has no bookmark")
    for number in sorted(set(expected) - set(found)):
        issues.append(f"bookmark {number} «{expected[number]}» has no heading")
    for number in sorted(set(found) - set(expected)):
        issues.append(f"heading {number} «{found[number][0]}» ({found[number][1]}) has no bookmark")
    for number in sorted(set(found) & set(expected)):
        title, name = found[number]
        if tokens(title) != tokens(expected[number]):
            issues.append(f"title differs for {number}: heading «{title}» / bookmark «{expected[number]}»")
        section = ".".join(number.split(".")[:2])
        if number.count(".") >= 2 and name != f"{part}-{section}.md":
            issues.append(f"heading {number} is in {name}")
    print(f"Differences: **{len(issues)}**\n")
    for issue in issues:
        print(f"- {issue}")
    problems += len(issues)

    print("\n## 4. Tables and figures\n\nNot checked by this script (visual check against the page image).")
    print(f"\nTotal to explain: {problems}")
    return problems


if __name__ == "__main__":
    check(sys.argv[1], sys.argv[2])
