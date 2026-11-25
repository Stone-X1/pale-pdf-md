# PALE PDF → Markdown

Local-first batch conversion for born-digital prose, archived forum threads and other text-heavy PDFs. It preserves source page references and flags problematic pages rather than inventing missing text. No API key or hosted language model is required. Not a universal mathematical PDF parser.

## macOS quick start (Apple Silicon)

Install Python 3.11+ using Homebrew if needed (`brew install python@3.12`). From this repository:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python -m pytest -q
pale-pdf-md --help
```

Convert an entire folder, including subfolders. Choose a **different** output folder outside the source directory:

```sh
pale-pdf-md '/path/to/PDF Library' -o '/path/to/Markdown Library' --workers 4
```

For a folder of regular prose/forum PDFs, optionally suppress repeated header/footer lines (original lines stay in JSONL):

```sh
pale-pdf-md '/path/to/PDF Library' -o '/path/to/Markdown Library clean' --workers 4 --strip-repeated-margins
```

Optional local OCR for suspect-encoding and image-only pages. Install language data first; initial installation requires internet, conversion does not:

```sh
brew install tesseract tesseract-lang
tesseract --list-langs
pale-pdf-md '/path/to/PDF Library' -o '/path/to/Markdown Library OCR' --workers 2 --ocr auto --lang chi_sim+eng
```

OCR text is explicitly unverified and the original text layer and visual snapshot remain. OCR does not reliably detect all garbling. For tables, poetry, code or complex layouts use `--profile literal` (preserves extracted lines, not full layout). For ordinary prose, default `prose` uses conservative geometry-based paragraph heuristics. Read original PDFs for exact quotations and complex formulae.

## Output

```text
Markdown Library/
  original-subfolder/
    original-name.pdf/
      original-name.md
      pages.jsonl
      manifest.json
      assets/page-000001.png
  batch-report-....json
```

`original-name.md` is readable in Obsidian with standard relative image links. `pages.jsonl` stores ordered source text lines, bounding boxes, source block IDs, removed margins, review flags and optional OCR. `manifest.json` stores source SHA-256, physical page count, configuration, review list, outline, and output file checksums. Page headings use 1-based physical page numbers; no assumption that printed page labels match. Each document is staged before installation. Existing conversions are reused only if source hash, options, and output hashes match; mismatches fail without overwriting. To change options or regenerate edited notes, use a new output directory. Keep original PDFs separately. Batch continues after individual conversion failures and returns nonzero if any fail. Keep review flags visible through the manifest; success does not certify text fidelity.

## Design and limits

- PyMuPDF performs local coordinate-based native text extraction and rasterization. Its AGPL license informs this project's AGPL-3.0-only licensing.
- Tesseract is an optional separate executable. The tool does not require OCR for native text; uncertain OCR is supplemental rather than replacing source text.
- Page snapshots preserve visual context for raster/vector content or detected layout/encoding errors. They are page images, not reconstructed tables or LaTeX. Some flags are false positives and some errors are undetectable. Formula conversion, exact multi-column reconstruction, link-annotation recovery, full cross-page paragraph joining and deeply nested forum quote parsing are not implemented in v0.1. Paragraph boundaries are heuristic; PDF page boundaries stay explicit. Original line extraction can itself be wrong.
- Default processing uses no network or AI. Treat PDFs as untrusted: update dependencies for security, run as a normal user, not root, and don't run concurrent invocations against the same output folder. Process isolation is not a security sandbox. Page images can require substantial disk space; DPI is configurable. Use a dedicated empty destination, not a live vault. No deletion of source files or automatic publishing.
- Keep private PDFs, Markdown, raw text, snapshots and reports **outside this code repository**. `.gitignore` is not a security boundary. Only publish source code, synthetic tests and docs. Review `git status` and `git ls-files` before pushing.

## Upstream references

- [PyMuPDF](https://github.com/pymupdf/PyMuPDF) — native extraction and rendering.
- [Tesseract](https://github.com/tesseract-ocr/tesseract) — optional local OCR.
- [pdfplumber](https://github.com/jsvine/pdfplumber), [Docling](https://github.com/docling-project/docling), [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) — alternatives considered; not runtime dependencies. Docling is a candidate for future complex layout/academic document support.

## Development

Run `python -m pytest -q`. CI tests Python 3.11/3.12 on Linux and macOS. Tests generate synthetic PDFs, never use private documents. The conversion code is original and uses upstream libraries via their public interfaces. License: AGPL-3.0-only (see LICENSE). No upstream endorsement is implied.

### Experimental text-first export of v0.1.0 libraries

`python tools/compact_export.py OLD_LIBRARY ORIGINAL_PDF_LIBRARY NEW_LIBRARY --expected N`
creates a separate derivative library without copying generated page screenshots.
It checks each original PDF, Markdown and JSONL against the original manifest,
keeps OCR candidates and review comments, replaces generated screenshot embeds
with comments, and stores losslessly compressed JSONL plus the original manifest
and a new export manifest. The original PDF remains necessary to inspect any
omitted visual content. No input is deleted. This is not a converter-cache format;
do not run the v0.1.0 converter against the new directory. Verify the export and
original PDFs before considering removal of the old library. Reruns verify and
skip existing exports; edited outputs are refused. Use an output directory
outside both inputs and cloud-synced locations.
