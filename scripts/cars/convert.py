"""Canadian Aviation Regulations (SOR/96-433) — XML to Markdown.

The source is the consolidated XML published by Justice Canada. One file per
section (CAR 602.115), in cars/<lang>/<subpart>/, a README per subpart with
its headings, and the schedules. The text is copied, never rewritten.

    convert.py fetch      download the two XML files at the pinned version
    convert.py convert    write the Markdown
    convert.py check      compare every file, word for word and in order,
                       with the text of the XML

Usage: convert.py [fetch] [convert] [check]   (no argument: convert and check)
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import sys
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Where the source files are read and the results written: this repository by
# default, or another folder (a private copy of the results, for instance).
DATA = Path(os.environ.get("AIM_CANADA_DATA", ROOT)).resolve()
UPSTREAM = "https://raw.githubusercontent.com/justicecanada/laws-lois-xml"
PINNED = "37bd482b1bbcff2da542853f6b14c7cf5b6f836f"  # commit of justicecanada/laws-lois-xml
# Set CARS_VERSION to read another commit (a newer one, to follow an amendment).
VERSION = os.environ.get("CARS_VERSION", PINNED)
LANGS = {
    "en": {"path": "eng/regulations/SOR-96-433.xml", "code": "CAR", "title": "Canadian Aviation Regulations (SOR/96-433)",
           "notice": "Unofficial copy of the Canadian Aviation Regulations, consolidated to {date}. "
                     "Only the version published by the Department of Justice Canada is official."},
    "fr": {"path": "fra/reglements/DORS-96-433.xml", "code": "RAC", "title": "Règlement de l'aviation canadien (DORS/96-433)",
           "notice": "Copie non officielle du Règlement de l'aviation canadien, codifié au {date}. "
                     "Seule la version publiée par le ministère de la Justice du Canada est officielle."},
}
# Differences that come from the source itself, so that a new one stands out.
# fr 604.04: the XML has no space between a word and the title that follows it.
KNOWN = {"fr": {"604.04"}}
FILE_CODE = "CAR"  # file names use the English code in both languages
TOKEN = re.compile(r"\d+(?:[.,]\d+)*|[^\W\d_]+")
LABELLED = ("Label", "Text", "MarginalNote")
INLINE_TAGS = {"Emphasis", "DefinedTermEn", "DefinedTermFr", "Sub", "Sup", "XRefExternal", "XRefInternal", "Language",
               "FootnoteRef", "Repealed", "Ins", "Del", "DefinitionRef", "LeaderRightJustified", "Leader", "IBR"}
INLINE_HOSTS = {"Text", "Label", "TitleText", "Caption", "title", "entry", "FormulaTerm", "FormulaConnector",
                "HistoricalNoteSubItem", "OriginatingRef", "AlternateText", "Formula", "FormulaText", "Reserved",
                "MarginalNote", "DefinitionRef"}


def source(lang: str) -> Path:
    return DATA / "sources" / "cars" / f"{lang}.xml"


def fetch() -> None:
    lines = ["# Sources — Canadian Aviation Regulations (SOR/96-433)", "",
             "Consolidated XML published by the Department of Justice Canada in its repository",
             f"<https://github.com/justicecanada/laws-lois-xml>, read at commit `{VERSION}`.", "",
             "The files are not stored here: `scripts/cars/convert.py fetch` downloads them at that commit.", "",
             "| Lang | File | Consolidated to | SHA-256 |", "|---|---|---|---|"]
    for lang, cfg in LANGS.items():
        target = source(lang)
        target.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(f"{UPSTREAM}/{VERSION}/{cfg['path']}", target)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        date = date_of(ET.parse(target).getroot(), "ConsolidationDate")
        lines.append(f"| {lang} | `{cfg['path']}` | {date} | `{digest}` |")
        print(f"fetched {target.relative_to(DATA)} {digest}")
    (DATA / "sources" / "cars" / "SOURCES.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def tag(el) -> str:
    return el.tag.rsplit("}", 1)[-1]


def clean(text: str) -> str:
    """Typographic normalisation, the only change made to the text."""
    text = text.replace("\u00a0", " ").replace("\u202f", " ").replace("\u2011", "-")
    return re.sub(r"\s+", " ", text)


def escape(text: str) -> str:
    return re.sub(r"([\\*`<>\[\]|])", r"\\\1", text)


def tokens(text: str) -> list[str]:
    return TOKEN.findall(clean(text))


def plain(el) -> str:
    return clean("".join(el.itertext())).strip()


# ---- inline ---------------------------------------------------------------------

def inline(el, lang: str) -> str:
    out = [escape(clean(el.text or ""))]
    for child in el:
        kind = tag(child)
        inner = inline(child, lang)
        core = inner.strip()
        if not core:
            wrapped = inner
        elif kind == "Emphasis" and child.get("style") == "bold":
            wrapped = f"**{core}**"
        elif kind == "Emphasis" and child.get("style") == "italic":
            wrapped = f"*{core}*"
        elif kind in ("DefinedTermEn", "DefinedTermFr"):
            own = (kind == "DefinedTermEn") == (lang == "en")
            wrapped = f"***{core}***" if own else f"*{core}*"
        elif kind == "Sub":
            wrapped = f"<sub>{core}</sub>"
        elif kind == "Sup":
            wrapped = f"<sup>{core}</sup>"
        elif kind == "msub":
            parts = [inline(p, lang).strip() or escape(clean(p.text or "")).strip() for p in child]
            texts = [escape(plain(p)) for p in child]
            wrapped = f"{texts[0]}<sub>{' '.join(texts[1:])}</sub>" if len(texts) > 1 else "".join(texts)
        elif kind == "mfrac":
            texts = [inline_node(p, lang) for p in child]
            wrapped = " / ".join(f"({t})" for t in texts)
        elif kind in INLINE_TAGS:
            wrapped = inner
        else:
            # A block inside running text (several paragraphs in a table
            # cell, the terms of a formula): keep it apart from its neighbours.
            wrapped = f" {core} "
            inner = wrapped
        if core and wrapped is not inner:
            lead = inner[: len(inner) - len(inner.lstrip())]
            trail = inner[len(inner.rstrip()):]
            wrapped = lead + wrapped + trail
        out.append(wrapped)
        out.append(escape(clean(child.tail or "")))
    return "".join(out)


def inline_node(el, lang: str) -> str:
    return re.sub(r" +", " ", inline(el, lang)).strip()


# ---- blocks ----------------------------------------------------------------------

class Writer:
    def __init__(self, lang: str):
        self.lang = lang
        self.lines: list[str] = []

    def para(self, text: str, depth: int) -> None:
        if text:
            self.lines += ["    " * depth + text, ""]

    def item(self, label: str, text: str, depth: int) -> None:
        self.lines += ["    " * depth + f"- {label} {text}".rstrip(), ""]

    def block(self, el, depth: int) -> None:
        kind = tag(el)
        if kind in ("TableGroup", "table"):
            self.table(el, depth)
        elif kind == "HistoricalNote":
            notes = [inline_node(n, self.lang) for n in el]
            lead = inline_node_text(el, self.lang)
            text = "; ".join(t for t in [lead] + notes if t)
            self.para(f"*{text}*" if text else "", depth)
        elif kind == "Heading":
            self.lines += ["#" * min(int(el.get("level", "2")) + 1, 6) + " " + heading_text(el, self.lang), ""]
        elif kind == "ScheduleFormHeading":
            self.lines += ["## " + heading_text(el, self.lang), ""]
        elif kind in ("ImageGroup", "Image"):
            for caption in el.iter():
                if tag(caption) == "Caption":
                    self.para(inline_node(caption, self.lang), depth)
            alt = " ".join(plain(a) for a in el.iter() if tag(a) == "AlternateText")
            names = [i.get("source", "") for i in el.iter() if tag(i) == "Image"]
            self.para(f"*\\[Image not copied: {', '.join(n for n in names if n)}\\]* {escape(alt)}".strip(), depth)
        elif kind in INLINE_HOSTS:
            self.para(inline_node(el, self.lang), depth)
        elif kind == "FormulaDefinition":
            term = next((c for c in el if tag(c) == "FormulaTerm"), None)
            label = inline_node(term, self.lang) if term is not None else ""
            texts = [inline_node(c, self.lang) for c in el if tag(c) == "Text"]
            self.item(label, " ".join(texts), depth)
            for child in el:
                if tag(child) not in ("FormulaTerm", "Text"):
                    self.block(child, depth + 1)
        else:
            self.generic(el, depth)

    def generic(self, el, depth: int, skip_label: bool = False) -> None:
        label = next((c for c in el if tag(c) == "Label"), None)
        texts = [c for c in el if tag(c) == "Text"]
        for note in el:
            if tag(note) == "MarginalNote":
                self.para(f"**{inline_node(note, self.lang)}**", depth)
        lead = inline_node_text(el, self.lang)
        body_depth = depth
        if label is not None and not skip_label:
            first = inline_node(texts[0], self.lang) if texts else ""
            self.item(inline_node(label, self.lang), " ".join(t for t in (lead, first) if t), depth)
            texts = texts[1:]
            lead = ""
            body_depth = depth + 1
        if lead:
            self.para(lead, body_depth)
        for text in texts:
            self.para(inline_node(text, self.lang), body_depth)
        for child in el:
            if tag(child) in LABELLED:
                continue
            self.block(child, body_depth)
            tail = escape(clean(child.tail or "")).strip()
            if tail:
                self.para(tail, body_depth)

    def table(self, el, depth: int) -> None:
        indent = "    " * depth
        for caption in el.iter():
            if tag(caption) in ("Caption", "title"):
                self.para(inline_node(caption, self.lang), depth)
        for group in el.iter():
            if tag(group) != "tgroup":
                continue
            names = [c.get("colname") for c in group if tag(c) == "colspec"]
            self.lines.append(indent + "<table>")
            for section in group:
                if tag(section) not in ("thead", "tbody", "tfoot"):
                    continue
                cell = "th" if tag(section) == "thead" else "td"
                for row in section:
                    cells = []
                    for entry in row:
                        attrs = ""
                        start, end = entry.get("namest"), entry.get("nameend")
                        if start in names and end in names and names.index(end) > names.index(start):
                            attrs += f' colspan="{names.index(end) - names.index(start) + 1}"'
                        if entry.get("morerows", "0") not in ("0", ""):
                            attrs += f' rowspan="{int(entry.get("morerows")) + 1}"'
                        cells.append(f"<{cell}{attrs}>{cell_html(entry, self.lang)}</{cell}>")
                    self.lines.append(indent + "<tr>" + "".join(cells) + "</tr>")
            self.lines.append(indent + "</table>")
            self.lines.append("")
        for child in el:
            if tag(child) not in ("table", "tgroup", "Caption", "title", "colspec", "thead", "tbody", "tfoot"):
                self.block(child, depth)  # notes under the table


def inline_node_text(el, lang: str) -> str:
    """Text placed directly in a block element, before its first child."""
    return escape(clean(el.text or "")).strip()


def cell_html(entry, lang: str) -> str:
    text = inline_node(entry, lang)
    text = text.replace("&", "&amp;").replace("\\<", "&lt;").replace("\\>", "&gt;")
    text = re.sub(r"(?<!\\)\*\*\*(.+?)(?<!\\)\*\*\*", r"<strong><em>\1</em></strong>", text)
    text = re.sub(r"(?<!\\)\*\*(.+?)(?<!\\)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\\)\*(.+?)(?<!\\)\*", r"<em>\1</em>", text)
    return re.sub(r"\\([\\*`\[\]|])", r"\1", text)


def heading_text(el, lang: str) -> str:
    parts = [inline_node(c, lang) for c in el]
    lead = inline_node_text(el, lang)
    return " — ".join(p for p in [lead] + parts if p)


# ---- conversion ------------------------------------------------------------------

def front(fields: list[tuple[str, str]], notice: str) -> str:
    lines = ["---"] + [f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in fields if value]
    return "\n".join(lines) + f"\n---\n\n> {notice}\n\n"


def date_of(root, name: str) -> str:
    node = next((e for e in root.iter() if tag(e) == name), None)
    if node is None:
        return ""
    parts = {tag(e): (e.text or "").strip() for e in node.iter()}
    return f"{parts.get('YYYY', '')}-{int(parts.get('MM', 0)):02d}-{int(parts.get('DD', 0)):02d}"


def units(lang: str):
    """The regulation as a list of units in order: (kind, key, elements, headings)."""
    root = ET.parse(source(lang)).getroot()
    body = next(c for c in root if tag(c) == "Body")
    out, stack, loose, subpart, counts = [], {}, [], None, Counter()
    for el in body:
        kind = tag(el)
        if kind == "Heading":
            level = int(el.get("level", "1"))
            stack = {k: v for k, v in stack.items() if k < level}
            stack[level] = heading_text(el, lang).replace("\\", "")
            loose.append(el)
        elif kind == "Section":
            label = plain(next(c for c in el if tag(c) == "Label"))
            subpart = label.split(".")[0]
            out.append({"kind": "section", "key": label, "subpart": subpart, "el": el,
                        "headings": [stack[k] for k in sorted(stack)], "before": loose})
            loose = []
        elif kind == "Schedule":
            counts[subpart] += 1
            out.append({"kind": "schedule", "key": f"{subpart}-schedule-{counts[subpart]}", "subpart": subpart,
                        "el": el, "headings": [stack[k] for k in sorted(stack)], "before": loose})
            loose = []
        else:
            loose.append(el)  # reserved numbers and the like
    for el in root:
        if tag(el) == "Schedule":
            counts["end"] += 1
            out.append({"kind": "schedule", "key": f"schedule-{counts['end']}", "subpart": "schedules",
                        "el": el, "headings": [], "before": []})
    if loose and out:
        out[-1].setdefault("after", []).extend(loose)
    return root, out


def convert(lang: str) -> None:
    cfg = LANGS[lang]
    root, items = units(lang)
    date = date_of(root, "ConsolidationDate")
    notice = cfg["notice"].format(date=date)
    out = DATA / "cars" / lang
    if out.exists():
        shutil.rmtree(out)
    readmes: dict[str, list[str]] = {}
    for item in items:
        folder = out / item["subpart"]
        folder.mkdir(parents=True, exist_ok=True)
        listing = readmes.setdefault(item["subpart"], [])
        for el in item["before"] + item.get("after", []):
            writer = Writer(lang)
            writer.block(el, 0)
            listing += writer.lines
        writer = Writer(lang)
        name = f"{FILE_CODE}-{item['key']}.md"
        if item["kind"] == "section":
            ident = f"{cfg['code']} {item['key']}"
            writer.generic(item["el"], 0, skip_label=True)
            fields = [("id", ident), ("number", item["key"]), ("heading", " › ".join(item["headings"])),
                      ("last_amended", item["el"].get("{http://justice.gc.ca/lims}lastAmendedDate", ""))]
            title = f"# {ident}\n\n"
            listing += [f"- [{ident}]({name})", ""]
        else:
            ident = f"{cfg['code']} {item['key']}"
            writer.generic(item["el"], 0)
            fields = [("id", ident), ("heading", " › ".join(item["headings"]))]
            title = ""
            listing += [f"- [{plain(item['el'])[:80]}…]({name})", ""]
        fields += [("lang", lang), ("consolidated", date), ("source", f"{UPSTREAM}/{VERSION}/{cfg['path']}")]
        (folder / name).write_text(front(fields, notice) + title + "\n".join(writer.lines).rstrip() + "\n",
                                   encoding="utf-8")
    for subpart, listing in readmes.items():
        fields = [("id", f"{cfg['code']} {subpart}"), ("lang", lang), ("consolidated", date)]
        text = front(fields, notice) + f"# {cfg['title']} — {subpart}\n\n" + "\n".join(listing).rstrip() + "\n"
        (out / subpart / "README.md").write_text(text, encoding="utf-8")
    print(f"{lang}: {sum(1 for i in items if i['kind'] == 'section')} sections, "
          f"{sum(1 for i in items if i['kind'] == 'schedule')} schedules, {len(readmes)} folders, consolidated to {date}")


# ---- check -----------------------------------------------------------------------

def markdown_tokens(path: Path, code: str, listing: bool = False) -> list[str]:
    raw = path.read_text(encoding="utf-8")
    body = raw.split("---\n", 2)[2]
    kept, seen_notice = [], False
    for line in body.split("\n"):
        if line.startswith("> ") and not seen_notice:
            seen_notice = True
            continue
        if line.startswith("# "):
            line = line[2:]
            if listing:
                continue  # the title of a README is ours
            line = line[len(code) + 1:] if line.startswith(code + " ") else line
        if listing and re.match(r"^- \[.*\]\(.*\)$", line):
            continue  # links to the files
        line = re.sub(r"\*\\\[Image not copied: [^\]]*\\\]\*", " ", line)
        line = re.sub(r"\\([\\*`<>\[\]|])", lambda m: "\x00" + str(ord(m.group(1))) + "\x01", line)
        line = re.sub(r"<[^>]+>", " ", line)
        line = html.unescape(line)
        line = re.sub(r"[*`|]", " ", line)
        line = re.sub(r"\x00(\d+)\x01", lambda m: chr(int(m.group(1))), line)
        line = re.sub(r"^\s*(#+|-) ", " ", line)
        kept.append(line)
    return tokens("\n".join(kept))


def check(lang: str) -> int:
    cfg = LANGS[lang]
    root, items = units(lang)
    out = DATA / "cars" / lang
    differing, keys, words, loose_xml = [], [], 0, Counter()
    for item in items:
        expected = tokens(" ".join(item["el"].itertext()))
        found = markdown_tokens(out / item["subpart"] / f"{FILE_CODE}-{item['key']}.md", cfg["code"])
        words += len(expected)
        if expected != found:
            keys.append(item["key"])
            position = next((i for i, (a, b) in enumerate(zip(expected, found)) if a != b), min(len(expected), len(found)))
            differing.append(f"{item['key']}: differs at word {position} — XML «{' '.join(expected[position:position + 6])}» "
                             f"/ Markdown «{' '.join(found[position:position + 6])}»")
        for el in item["before"] + item.get("after", []):
            loose_xml.update(tokens(" ".join(el.itertext())))
    loose_md = Counter()
    for readme in out.glob("*/README.md"):
        loose_md.update(markdown_tokens(readme, cfg["code"], listing=True))
    body = next(c for c in root if tag(c) == "Body")
    every = Counter(tokens(" ".join(body.itertext())))
    for el in root:
        if tag(el) == "Schedule":
            every.update(tokens(" ".join(el.itertext())))
    written = Counter()
    for path in out.glob("*/*.md"):
        written.update(markdown_tokens(path, cfg["code"], listing=path.name == "README.md"))
    lines = [f"# Fidelity report — {cfg['title']} — {lang}", "",
             f"Source: justicecanada/laws-lois-xml at {VERSION}, consolidated to {date_of(root, 'ConsolidationDate')}.", "",
             f"Sections and schedules compared word for word, in order: {len(items)} ({words} words). "
             f"Files that differ: **{len(differing)}**.", ""]
    lines += [f"- {d}" for d in differing]
    heading_gap = (loose_xml - loose_md) + (loose_md - loose_xml)
    lines += ["", f"Headings and reserved numbers (in the README files), word counts that differ: **{sum(heading_gap.values())}**.",
              "", f"Whole regulation, every word of the XML against every word written: missing **{sum((every - written).values())}**, "
                  f"extra **{sum((written - every).values())}**."]
    if every - written:
        lines.append(f"\nMissing: {dict((every - written).most_common(40))}")
    if written - every:
        lines.append(f"\nExtra: {dict((written - every).most_common(40))}")
    report = DATA / "cars" / "reports" / f"{lang}.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{lang}: {len(items)} units, {words} words, {len(differing)} files differ, "
          f"missing {sum((every - written).values())}, extra {sum((written - every).values())} -> {report.relative_to(DATA)}")
    return len([k for k in keys if k not in KNOWN.get(lang, ())])


def main() -> None:
    steps = sys.argv[1:] or ["convert", "check"]
    unexpected = 0
    if "fetch" in steps:
        fetch()
    for lang in LANGS:
        if "convert" in steps:
            convert(lang)
        if "check" in steps:
            unexpected += check(lang)
    if unexpected:
        sys.exit(f"{unexpected} file(s) differ from the XML and are not listed in KNOWN")


if __name__ == "__main__":
    main()
