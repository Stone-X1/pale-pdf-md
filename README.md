# PALE PDF MD

**Local PDF → Markdown reading libraries, with source provenance.**

[v0.3.0](https://github.com/Stone-X1/pale-pdf-md/releases/tag/v0.3.0) · Python 3.11+ · macOS / Linux · AGPL-3.0-only

Convert one PDF or a directory of PDFs into a navigable Markdown library for
Obsidian or other Markdown readers. Runs locally; no API key or hosted AI service.
Optimized for prose and long archives, not exact page-layout reproduction.

## Install from source

Use Python 3.11 or 3.12 on macOS or Linux. No account or API key is needed.
These commands install into an isolated environment, not your system Python:

```sh
git clone --branch v0.3.0 https://github.com/Stone-X1/pale-pdf-md.git
cd pale-pdf-md
python3.12 -m venv .venv   # Python 3.11 works too
. .venv/bin/activate
python -m pip install .
pale-pdf-md --version
pale-pdf-md doctor
```

On macOS, `brew install python@3.12` can supply Python if you need it. The
demo and text extraction do not need Tesseract. If you want OCR, install
Tesseract and the language packs you need (`brew install tesseract
tesseract-lang` on macOS; for Debian/Ubuntu, `tesseract-ocr`,
`tesseract-ocr-eng` and, for simplified Chinese, `tesseract-ocr-chi-sim`).
Check the requested packs with `pale-pdf-md doctor --require-ocr --lang chi_sim+eng`.
FontTools is optional for advanced font recovery (`python -m pip install '.[font]'`).

## See it work in one command

From the cloned repository, with the virtual environment still active:

```sh
python examples/run_demo.py
```

This generates a two-page sample PDF in a fresh temporary directory, converts
it with OCR off, verifies the publication, and prints the Markdown file and
index paths. No downloads or private files are needed to run this demo after
installation. Here is the actual [generated Markdown](examples/demo-output.md):

> **A field guide**
> Before dawn
> The observatory opens just before dawn.
>
> Field notes
> Bring a pencil and record the sky conditions.

## Convert and read

```sh
pale-pdf-md convert-reading '/path/to/pdfs' -o "$HOME/LocalLibrary/MyReading" \
  --workers 4 --ocr auto --lang chi_sim+eng --visuals
pale-pdf-md verify-reading "$HOME/LocalLibrary/MyReading"
```

Use `--ocr off` (the default) if you do not need OCR; use `--lang eng` for
English-only OCR. Omit `--visuals` for text only. The output path must be new
and separate from your PDFs. Add `--expected N` if you know the source count.
One PDF is also accepted. Open `MyReading/Notes` as an Obsidian vault, then open
`00-阅读目录.md`. Optional typography: copy `extras/obsidian/pale-reading.css`
from the source tree to the vault's `.obsidian/snippets/` and enable it in
Appearance → CSS snippets.

```text
MyReading/                 # Generated reading publication
  Notes/                   # Open this folder in Obsidian
    00-阅读目录.md
    Example.md
    Long book.md           # Volume index
    Long book.volumes/
      001.md
      002.md
    _PDF_Visuals/          # Optional linked image appendices and assets
  Index/                   # Physical PDF page / paragraph mapping
  publication-report.json
  visual-report.json       # Only with --visuals
MyReading-evidence/        # Separate, retained extraction records and manifests
```

The reading publication removes physical page headings from prose, prefers
usable native text, and joins probable cross-page continuations. It preserves
uncertainty markers and original repetitions. Long documents are split at
paragraph boundaries (default target 120,000 characters per volume). Images
are selected by geometry and stored as linked supplements, not placed inline.
The default visual asset budget is 4 GiB (`--max-gib`); exceeding it fails the
export rather than silently dropping images. Source PDFs are still required
for full fidelity. The program may use intermediate disk space in addition to
both output libraries; the default 5 GiB free-space reserve is not a quota.

## Reuse and troubleshoot

- `pale-pdf-md --help`, `pale-pdf-md convert-reading --help`: command options.
- `pale-pdf-md doctor --require-ocr`: check local OCR engine and language packs.
- `pale-pdf-md verify-reading PUBLICATION`: check generated continuous, published
  or illustrated reading artifacts. Run before editing notes. Integrity is not
  transcription accuracy; edited notes intentionally no longer match the report.
- `pale-pdf-md verify EVIDENCE --pdf-root PDFS`: check page-oriented evidence and
  original sources. For single-file evidence, use an isolated PDF directory.
- `convert-reading PDFS -o NEW --evidence EXISTING`: reuse a complete text-first
  extraction library without rerunning extraction or OCR. Previously approved
  encoding recovery in evidence is retained, but new source-specific mappings
  are never automatically approved. `--ocr` and `--lang` apply only to fresh
  extraction; changing them does not update existing evidence.
- After interrupted extraction, resume `convert PDFS -o EVIDENCE` with the same
  version and extraction options before reusing evidence. Older partial libraries
  need the original version; complete supported older libraries can be reused.
- To preserve a previous normalized reading export, continue with the separate
  `continuous-export`, `publish-reading`, `illustrate` stages instead of starting
  again from evidence.

See [advanced commands and recovery workflows](docs/advanced.md) for diagnostic
options, old library formats and migration. See [release notes](CHANGELOG.md#030) for tested scope and limitations.

## Limitations

This is a reading export, not a universal PDF parser. Multi-column reading order, paragraph
boundaries, typography, small figures, scan recognition and mixed fonts can be
wrong. Tables are not reconstructed into verified structured data; some are
preserved as images. Images may be missed. No reliable equation conversion or
semantic chapter inference is promised. Use the original PDF when quoting or
verifying important claims. Never treat OCR candidates as confirmed transcription.
The pipeline runs offline after dependencies are installed. Keep PDFs, converted
text, review files and generated indexes out of the public code repository.

## Development and license

```sh
python -m pip install -e '.[test]'
python -m pytest -q
```

CI is configured for macOS and Linux, Python 3.11 and 3.12. Tests use generated
fixtures; real private archive samples are not shipped. This project uses
[PyMuPDF](https://github.com/pymupdf/PyMuPDF) and optionally
[Tesseract](https://github.com/tesseract-ocr/tesseract). Licensed under
[AGPL-3.0-only](LICENSE). No upstream endorsement implied.
