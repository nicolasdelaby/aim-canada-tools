"""Run the whole chain: extract, render and check.

Usage: convert.py [lang ...] [PART ...]
With no argument, every language and every part of aim.toml. The fidelity
report of each part is written to aim/reports/<lang>-<PART>.md.
"""
from __future__ import annotations

import contextlib
import io
import sys
import traceback

import check
import extract
import render

CONFIG = extract.CONFIG


def main() -> None:
    args = sys.argv[1:]
    langs = [a for a in args if a in CONFIG["lang"]] or list(CONFIG["lang"])
    parts = [a for a in args if a in CONFIG["parts"]] or CONFIG["parts"]
    reports = extract.DATA / "aim" / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    for lang in langs:
        source = extract.open_source(lang)
        for part in parts:
            try:
                extract.save(lang, part, source)
                renderer = render.render(lang, part)
                for warning in renderer.warnings:
                    print("  warning:", warning)
                buffer = io.StringIO()
                with contextlib.redirect_stdout(buffer):
                    check.check(lang, part)
                text = buffer.getvalue()
                (reports / f"{lang}-{part}.md").write_text(text, encoding="utf-8")
                print("  " + text.strip().splitlines()[-1], flush=True)
            except Exception:  # one part failing must not hide the others
                print(f"  FAILED {lang} {part}")
                traceback.print_exc()


if __name__ == "__main__":
    main()
