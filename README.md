# aim-canada-tools

Scripts that convert two Canadian aviation references to Markdown, one file per numbered
section, in English and in French, and then **check the result against the source**:

| Document | Source | Script |
|---|---|---|
| Transport Canada Aeronautical Information Manual (TC AIM, TP 14371) | the tagged "accessible" PDF of the complete manual | `scripts/aim/` |
| Canadian Aviation Regulations (SOR/96-433) | the XML published by Justice Canada | `scripts/cars/` |

The goal is a copy that a person or a language model can search and quote by section
number (`RAC-3.6.md`, `CAR-602.115.md`) without the errors of a retyped or summarised
text. The conversion is done by a script, never by hand and never by a language model:
the text is copied, not rewritten.

> **This repository holds the tools, not the converted text.** See `NOTICE.md`.
> What you produce is an unofficial copy: only the documents published by Transport Canada
> and by the Department of Justice Canada are authoritative. An out-of-date rule is a
> real risk for a pilot: check the edition and date at the top of each file.

## Canadian Aviation Regulations

Python 3.11 or later, nothing to install.

```
python3 scripts/cars/convert.py fetch convert check
```

- `fetch` downloads the English and French XML from
  [justicecanada/laws-lois-xml](https://github.com/justicecanada/laws-lois-xml) at the commit
  pinned in the script (`CARS_VERSION=<commit>` reads another one) and records their SHA-256.
- `convert` writes `cars/<lang>/<subpart>/CAR-<number>.md`, with a `README.md` per subpart.
- `check` compares every file with the XML **word for word and in order**, and writes
  `cars/reports/<lang>.md`. It fails if a file differs and is not a known defect of the source.

## TC AIM

Needs Python 3.11 or later, `pip install -r requirements.txt`, and
[poppler](https://poppler.freedesktop.org/) (`pdftotext`, `pdftohtml`, `pdftoppm`).

1. Download the complete manual, "accessible PDF", in each language from the TC AIM page of
   Transport Canada. Its site refuses scripted clients: use a web browser. The addresses
   and the SHA-256 of edition 2026-2 are in `sources/aim/2026-2/SOURCES.md`.
2. Put the files where `aim/aim.toml` expects them (`sources/aim/<edition>/`). For another
   edition, change the edition, the date and the paths in `aim/aim.toml`.
3. Run:

```
python3 scripts/aim/convert.py            # every part, both languages
python3 scripts/aim/convert.py en RAC     # one language, one part
```

It runs three steps: `extract.py` reads the structure tree of the PDF into blocks,
`render.py` writes `aim/<lang>/<PART>/<PART>-<number>.md` and cuts the figures out as
images, `check.py` writes a fidelity report to `aim/reports/<lang>-<PART>.md`.

### What the check of the AIM covers, and what it does not

A PDF does not give its text as plainly as XML does, so this check is weaker than the
one of the regulations. Each report compares the Markdown with an independent reading of
the same pages by `pdftotext`:

- **Text**: words of the pages that are absent from the Markdown, and the reverse.
- **Numbers**: every number of the pages against every number written.
- **Structure**: the bookmarks of the PDF against the headings and the files.
- **Not checked**: that tables and figures read the same as on the page, and the exact
  order of the words. For a value read in a table or a figure, open the page of the PDF
  given at the top of the file.

Each report ends with a count of what remains to explain. It is not zero for every part.

## Writing the results elsewhere

Set `AIM_CANADA_DATA` to another folder to read the sources from it and write the results
into it, instead of this repository:

```
AIM_CANADA_DATA=../my-copy python3 scripts/cars/convert.py fetch convert check
```

## Français

Scripts qui convertissent en Markdown le Manuel d'information aéronautique de Transports
Canada (AIM de TC) et le Règlement de l'aviation canadien, un fichier par section
numérotée, en anglais et en français, puis contrôlent le résultat contre la source. Ce
dépôt contient les outils, pas les textes convertis : voir `NOTICE.md`. Ce que vous
produisez est une copie non officielle ; seules les versions publiées par Transports
Canada et par le ministère de la Justice du Canada font foi.
