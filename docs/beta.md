# v0.3.0 beta 2

This release candidate consolidates the existing text-first evidence, reviewed
encoding recovery, continuous reading, publication and visual supplement tools.
The public entry point is `convert-reading`, with `doctor` and `verify-reading`.
All existing advanced commands remain available. Python package version is
`0.3.0b2` (PEP 440). Beta 2 changes build metadata only; the conversion
behavior and evidence formats are unchanged from beta 1.

## Compatibility and scope

- Existing evidence and reading libraries are not migrated or overwritten.
- A complete v0.1 compact or v0.2 text-first evidence library may be reused if
  its format and inventory verify; full-snapshot evidence must be compacted first.
- Resume partial extraction with the original software version and options.
- Native text, OCR and glyph-repair quality still depend on the original PDF.
- The standard pipeline does not run private corpus-specific recovery approvals.
- Image appendices are not complete representations of original page layout.
- The full 301-document archive was verified at the earlier Fusion stage;
  the latest publication/illustration stages have not been run on that entire archive.
- The five-document sample was rerun using the installed beta wheel and existing
  extraction evidence: 3,176 pages, 16 reading files and four image assets; all
  five publications passed verification. It contains very few
  eligible images and does not establish general table recognition accuracy.

## Release checks

From a clean source checkout, install `.[test]`, run pytest and build/install a
wheel. Check `--version`, `doctor`, `convert-reading` on a synthetic PDF, and
`verify-reading` on the resulting publication. CI covers Python 3.11/3.12 on
macOS/Linux after publication; local checks alone do not establish matrix success.

Publish code and synthetic tests only. Do not upload private source PDFs, Markdown
libraries, source-specific mapping files, or audit records. Inspect the intended
remote and visibility before pushing. A beta tag is not a claim of stable release.

Local beta 1 verification used Linux, Python 3.13.5, PyMuPDF 1.26.7 and the
already installed local dependencies. The wheel was installed offline into a
separate environment with those dependencies available. Full dependency download,
macOS and CI matrix execution remained unverified for that beta. The beta 2
wheel was verified on macOS with Python 3.12 and local dependencies.
Cross-platform CI is not implied by this local check.
