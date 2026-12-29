"""Stages 2 and 3 — split the blocks by section and write the Markdown.

Reads build/<lang>/<PART>.json (written by extract.py) and writes one file
per numbered section in aim/<lang>/<PART>/, one per chapter, a README for the
part, and the figures as images. Never reads the PDF text: only the figures
are cut out of the pages.
"""
from __future__ import annotations

import os
import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Where the source files are read and the results written: this repository by
# default, or another folder (a private copy of the results, for instance).
DATA = Path(os.environ.get("AIM_CANADA_DATA", ROOT)).resolve()
CONFIG = tomllib.loads((ROOT / "aim" / "aim.toml").read_text(encoding="utf-8"))
BR = "\u2028"
BULLETS = {"", "•", "–", "—", "-", "◦", "▪", "■"}
DPI = 150


def html_inline(text: str) -> str:
    text = text.replace("&", "&amp;").replace("\\<", "&lt;").replace("\\>", "&gt;")
    text = re.sub(r"(?<!\\)\*\*(.+?)(?<!\\)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\\)\*(.+?)(?<!\\)\*", r"<em>\1</em>", text)
    text = re.sub(r"\\([\\*`\[\]])", r"\1", text)
    return text.replace(BR, "<br>")


def alt_md(text: str) -> str:
    return text.replace("[", "(").replace("]", ")")


def alt_html(text: str) -> str:
    return text.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def md_inline(text: str) -> str:
    return text.replace(BR, "<br>")


class Renderer:
    def __init__(self, data: dict):
        self.data = data
        self.lang = data["lang"]
        self.part = data["part"]
        self.cfg = CONFIG["lang"][self.lang]
        self.out = DATA / "aim" / self.lang / self.part
        self.figures: list[tuple[dict, str]] = []
        self.warnings: list[str] = []

    # ---- splitting ----------------------------------------------------------

    def split(self) -> list[dict]:
        """Units in order: the part preamble, then chapters and sections."""
        units = [{"kind": "part", "number": None, "title": self.data["title"], "blocks": [], "chapter": None}]
        chapter = None
        for block in self.data["blocks"]:
            if block["type"] == "heading" and block["number"]:
                parts = block["number"].split(".")
                if len(parts) == 2 and parts[1] == "0":
                    chapter = block
                    units.append({"kind": "chapter", "number": block["number"], "title": block["title"],
                                  "blocks": [], "chapter": block, "page": block["page"]})
                    continue
                if len(parts) == 2:
                    units.append({"kind": "section", "number": block["number"], "title": block["title"],
                                  "blocks": [], "chapter": chapter, "page": block["page"]})
                    continue
                current = units[-1]["number"]
                prefix = current[:-2] if current and current.endswith(".0") else current
                if current is None or not block["number"].startswith(prefix + "."):
                    self.warnings.append(f"heading {block['number']} sits under {current}")
            elif block["type"] == "heading" and len(units) == 1 and not units[0]["blocks"]:
                continue  # the part title itself
            units[-1]["blocks"].append(block)
        return units

    # ---- blocks to Markdown ---------------------------------------------------

    def figure_name(self, block: dict) -> str:
        index = sum(1 for b, _ in self.figures if b["page"] == block["page"]) + 1
        name = f"{self.part}-p{block['page']}-{index}.png"
        self.figures.append((block, name))
        return name

    def cell_text(self, cell: dict, html: bool) -> str:
        chunks = []
        for block in cell["blocks"]:
            if block["type"] == "item":
                label = "" if block["label"] in BULLETS else block["label"] + " "
                chunks.append(("• " if not label else label) + block["text"])
            elif block["type"] in ("para", "caption"):
                chunks.append(block["text"])
            elif block["type"] == "figure":
                name = self.figure_name(block)
                chunks.append(f'<img src="figures/{name}" alt="{alt_html(block["alt"])}">' if html
                              else f"![{alt_md(block['alt'])}](figures/{name})")
            elif block["type"] == "table":
                chunks.append(" ".join(self.cell_text(c, html) for row in block["rows"] for c in row["cells"]))
        text = BR.join(c for c in chunks if c)
        return html_inline(text) if html else md_inline(text).replace("|", "\\|")

    def table(self, block: dict, indent: str) -> list[str]:
        rows = block["rows"]
        if not rows:
            return []
        spans = any(c["colspan"] > 1 or c["rowspan"] > 1 for r in rows for c in r["cells"])
        widths = {len(r["cells"]) for r in rows}
        head_rows = [r for r in rows if r["head"] or all(c["header"] for c in r["cells"])]
        simple = not spans and len(widths) == 1 and len(head_rows) == 1 and head_rows[0] is rows[0]
        lines = []
        if simple:
            for i, row in enumerate(rows):
                lines.append(indent + "| " + " | ".join(self.cell_text(c, False) for c in row["cells"]) + " |")
                if i == 0:
                    lines.append(indent + "|" + "---|" * len(row["cells"]))
            return lines
        lines.append(indent + "<table>")
        for row in rows:
            cells = []
            for c in row["cells"]:
                tag = "th" if c["header"] else "td"
                attrs = (f' colspan="{c["colspan"]}"' if c["colspan"] > 1 else "") + \
                        (f' rowspan="{c["rowspan"]}"' if c["rowspan"] > 1 else "")
                cells.append(f"<{tag}{attrs}>{self.cell_text(c, True)}</{tag}>")
            lines.append(indent + "<tr>" + "".join(cells) + "</tr>")
        lines.append(indent + "</table>")
        return lines

    def body(self, blocks: list[dict]) -> str:
        lines: list[str] = []
        for block in blocks:
            kind = block["type"]
            indent = "    " * block.get("depth", 0)
            if kind == "heading":
                if block["number"]:
                    level = max(2, len(block["number"].split(".")) - 1)
                    title = f"{block['number']} {block['title']}"
                else:
                    level, title = 2, block["title"]
                lines += ["#" * min(level, 6) + " " + title, ""]
            elif kind == "item":
                label = "" if block["label"] in BULLETS else block["label"] + " "
                lines += [f"{indent}- {label}{md_inline(block['text'])}".rstrip(), ""]
            elif kind in ("para", "caption"):
                lines += [indent + md_inline(block["text"]), ""]
            elif kind == "figure":
                name = self.figure_name(block)
                lines += [f"{indent}![{alt_md(block['alt'])}](figures/{name})", ""]
            elif kind == "table":
                lines += self.table(block, indent) + [""]
        return "\n".join(lines).rstrip() + "\n"

    # ---- files ----------------------------------------------------------------

    def pages(self, unit: dict) -> str:
        found = [b[key] for b in unit["blocks"] for key in ("page", "page_end") if b.get(key)]
        if unit.get("page"):
            found.append(unit["page"])
        if not found:
            return ""
        return str(min(found)) if min(found) == max(found) else f"{min(found)}-{max(found)}"

    def front(self, unit: dict, ident: str) -> str:
        chapter = unit.get("chapter")
        fields = [("id", ident), ("part", self.part), ("number", unit["number"]), ("title", unit["title"])]
        if unit["kind"] == "section" and chapter:
            fields.append(("chapter", f"{chapter['number']} {chapter['title']}"))
        fields += [("lang", self.lang), ("edition", CONFIG["edition"]), ("effective", CONFIG["effective"]),
                   ("source", self.cfg["url"]), ("source_pages", self.pages(unit))]
        if self.data["local_code"] != self.part:
            fields.insert(2, ("part_local", self.data["local_code"]))
        lines = ["---"]
        for key, value in fields:
            if value is None:
                continue
            lines.append(f"{key}: {json.dumps(str(value), ensure_ascii=False)}")
        notice = self.cfg["notice"].format(edition=CONFIG["edition"], effective=CONFIG["effective"])
        return "\n".join(lines) + f"\n---\n\n> {notice}\n\n"

    def write(self) -> None:
        if self.out.exists():
            shutil.rmtree(self.out)
        (self.out / "figures").mkdir(parents=True)
        units = self.split()
        index_lines: list[str] = []
        for i, unit in enumerate(units):
            if unit["kind"] == "part":
                continue
            ident = f"{self.part} {unit['number']}"
            name = f"{self.part}-{unit['number']}.md"
            text = self.front(unit, ident) + f"# {ident} {unit['title']}\n\n" + self.body(unit["blocks"])
            if unit["kind"] == "chapter":
                index_lines.append(f"\n## {unit['number']} {unit['title']}\n")
                index_lines.append(f"- [{ident}]({name}) {unit['title']}")
                listing = []
                for later in units[i + 1:]:
                    if later["kind"] != "section":
                        break
                    listing.append(f"- [{self.part} {later['number']}]({self.part}-{later['number']}.md) {later['title']}")
                if listing:
                    text = text.rstrip() + "\n\n---\n\n" + "\n".join(listing) + "\n"
            else:
                index_lines.append(f"- [{ident}]({name}) {unit['title']}")
            (self.out / name).write_text(text, encoding="utf-8")
        part_unit = units[0]
        part_unit.update(kind="part", number=None)
        readme = self.front({"kind": "part", "number": None, "title": self.data["title"], "blocks": self.data["blocks"]},
                            self.part)
        readme += f"# {self.data['title']}\n\n"
        if part_unit["blocks"]:
            readme += self.body(part_unit["blocks"]) + "\n"
        readme += "---\n\n"
        readme += "\n".join(index_lines).strip() + "\n"
        (self.out / "README.md").write_text(readme, encoding="utf-8")
        self.cut_figures()

    def cut_figures(self) -> None:
        pdf = DATA / self.cfg["pdf"]
        scale = DPI / 72
        for block, name in self.figures:
            if not block.get("bbox"):
                self.warnings.append(f"figure without a box on page {block['page']}")
                continue
            x0, y0, x1, y1 = block["bbox"]
            height = 792.0
            args = ["pdftoppm", "-r", str(DPI), "-f", str(block["page"]), "-l", str(block["page"]),
                    "-x", str(int(x0 * scale)), "-y", str(int((height - y1) * scale)),
                    "-W", str(int((x1 - x0) * scale) + 1), "-H", str(int((y1 - y0) * scale) + 1),
                    "-png", "-singlefile", str(pdf), str(self.out / "figures" / name[:-4])]
            subprocess.run(args, check=True)


def render(lang: str, part: str) -> Renderer:
    data = json.loads((DATA / "build" / "aim" / lang / f"{part}.json").read_text(encoding="utf-8"))
    renderer = Renderer(data)
    renderer.write()
    return renderer


def main() -> None:
    renderer = render(sys.argv[1], sys.argv[2])
    files = len(list(renderer.out.glob("*.md")))
    print(f"{renderer.lang} {renderer.part}: {files} files, {len(renderer.figures)} figures")
    for warning in renderer.warnings:
        print("  warning:", warning)


if __name__ == "__main__":
    main()
