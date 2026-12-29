# Contributing

Issues and pull requests are welcome, in English or in French.

- **The text is never rewritten.** A change that makes the output read better but differ
  from the source is a regression. Typography may be normalised (non-breaking spaces,
  non-breaking hyphens), nothing else.
- **No language model in the conversion.** The scripts must give the same files from the
  same sources, every time.
- **Do not add the converted text** of the TC AIM, nor its PDF, to an issue, a pull
  request or a test: see `NOTICE.md`. A section number and a page number are enough to
  point at a defect.
- **Every pull request runs the check of the regulations** (`scripts/cars/convert.py fetch
  convert check`). For a change to `scripts/aim/`, run `scripts/aim/convert.py` on your
  own copy of the manual and say in the pull request how the "Total to explain" of the
  reports moved.
