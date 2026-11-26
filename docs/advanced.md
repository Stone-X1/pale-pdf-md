# Advanced commands and historical recovery workflows

Local-first, text-first batch conversion of prose and archived PDFs to Markdown, with page-level provenance. No hosted model or API key. AGPL-3.0-only. This guide preserves the detailed experimental workflows developed before v0.3.0 beta. For current installation and the standard reading pipeline see [README](../README.md).

## Install (macOS / Linux)

Python 3.11+; optional local Tesseract. On macOS: `brew install python@3.12 tesseract tesseract-lang`.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python -m pytest -q
pale-pdf-md --help
```

## Convert

```sh
pale-pdf-md scan '/path/to/PDF Library'
pale-pdf-md convert '/path/to/PDF Library' -o "$HOME/LocalLibrary/Markdown Library" --workers 4
# Optional Chinese and English OCR:
pale-pdf-md convert '/path/to/PDF Library' -o "$HOME/LocalLibrary/OCR Library" --workers 4 --ocr auto --lang chi_sim+eng --strip-repeated-margins
```

Without `-o`, the destination is `~/LocalLibrary/pale-pdf-md/<input name>`. Potential iCloud locations (Desktop, Documents, Mobile Documents) are conservatively blocked unless `--allow-cloud-output` is supplied; this is not a universal sync detector. Use separate source and destination folders. Never run concurrent invocations against one library. Existing output is reused only when source hash, version, extraction options and artifacts match. A mismatch is refused; use a new directory. Legacy positional convert syntax is supported. Individual file failures are reported with a nonzero exit status. Completed documents are not overwritten. `--quiet` suppresses per-page heartbeat, not completion records.

Default `--assets text` stores no permanent PNG files. OCR uses a temporary raster, removed after recognition. `--assets full` explicitly opts into full page screenshots and may consume very large disk space. Original PDFs remain necessary for omitted visual information. `--min-free-gib 5` (default) is a periodic free-space guard, not a hard quota or guarantee; concurrent writers and large pages can consume additional space. `--profile literal` preserves extracted line breaks, not exact layout. `--strip-repeated-margins` removes likely repetitive margins from Markdown but preserves them in canonical records.

## Output

```text
Markdown Library/
  original-subfolder/
    original-name.pdf/
      original-name.md
      pages.jsonl.gz
      manifest.json
  batch-report-....json
```

Compressed JSONL records preserve ordered native lines, bounding boxes, source block IDs, removed margins, flags and OCR candidates. The manifest stores source SHA-256, configuration, physical page count, statistics, outline, and artifact hashes. OCR candidates are explicitly unverified; native text is preserved separately. Page headings use 1-based physical PDF pages rather than printed labels. Optional full screenshots are stored under `assets/`. Each document uses staging before installation. Source PDFs are never intentionally changed.

## Verify existing libraries (including compact export v0.1)

```sh
pale-pdf-md verify '/path/to/Markdown Library' --pdf-root '/path/to/PDF Library' --expected 301
pale-pdf-md report '/path/to/Markdown Library'
pale-pdf-md inspect '/path/to/Markdown Library/example.pdf'
```

Verify works without the deleted old conversion directory. It checks artifact hashes, decompressed legacy raw-data hash, sequential page records, Markdown physical page headings, and (with `--pdf-root`) PDF inventory, hashes and page counts. Without the PDF root, only output integrity is checked. It does not certify recognition accuracy or authorial fidelity. Manifests are local checksums, not signed attestations. `report` aggregates manifest statistics, not an integrity check.

## Quality audit and re-render

```sh
pale-pdf-md audit '/path/to/Markdown Library' --pdf-root '/path/to/PDF Library' -o "$HOME/LocalLibrary/PDF Audit" --per-group 24 --seed 2026
pale-pdf-md render '/path/to/Markdown Library/example.pdf' -o "$HOME/LocalLibrary/example-rendered.md" --profile literal
```

Audit selects up to N pages per mutually exclusive category (native, OCR, suspect encoding, visual/layout, other review) using reproducible reservoir sampling; sparse groups can yield fewer samples. The selected documents are verified before page images are rendered. `INDEX.md`, page images, Markdown excerpts, and raw page records support manual comparison. This is a diagnostic sample, not a statistical accuracy estimate. Audit output contains private source text: never commit it. For v0.1 full-snapshot inputs the Markdown excerpt may refer to images in the original library; the audit page PNG is the comparison reference.

Render reads existing compressed records, retains recorded margin-removal decisions, and creates a separate Markdown file without re-running OCR or changing the library. It omits page images. It is not byte-identical to the original Markdown. Existing output files are refused.

The older migration tool remains available: `python tools/compact_export.py OLD_LIBRARY ORIGINAL_PDF_LIBRARY NEW_LIBRARY --expected N`. It only accepts v0.1.0 manifests and never deletes inputs. Do not convert again against an existing compact library; use verify and render instead.

## Limits and development

File-level parallelism is retained; progress heartbeats appear during the extraction loop, not during a blocked OCR subprocess or the margin pre-pass. Page-level OCR scheduling and checkpoint/resume, precise tables and LaTeX are not implemented. See the later reading stages for cross-page joining and selective visuals. The heuristic reading order, encoding detection, and paragraph reconstruction are imperfect. Check original PDFs before quoting or drawing conclusions. Keep originals separate. Treat PDFs as untrusted and run without elevated privileges. Process isolation is not a security sandbox.

PyMuPDF ([upstream](https://github.com/pymupdf/PyMuPDF)) is the extraction/rendering engine; [Tesseract](https://github.com/tesseract-ocr/tesseract) is optional OCR. Alternatives considered: [pdfplumber](https://github.com/jsvine/pdfplumber), [Docling](https://github.com/docling-project/docling), [pypdfium2](https://github.com/pypdfium2-team/pypdfium2). The AGPL-3.0-only license is compatible with the open-source PyMuPDF distribution. No upstream endorsement implied.

Run `python -m pytest -q`. CI covers macOS/Linux and Python 3.11/3.12 when published. Tests use synthetic documents only. Keep all private source and output files outside the repository; inspect `git ls-files` and the full history before publishing. `.gitignore` is not a privacy boundary. No automatic publishing.

### Diagnostic encoding scan (experimental)

`pale-pdf-md encoding-scan LIBRARY -o NEW_REPORT_DIRECTORY --expected 301`

Reads existing page records (native or compact), verifies their artifact hashes and page sequence, and reports candidates for the observed CJK +0x49CA mapping with explicit digit/punctuation mappings. Other signature/control-character findings are marked separately. `findings.jsonl` lists all flagged page locations; `PREVIEW.md` contains a bounded sample of candidate decoded text for comparison with the original PDFs. No OCR or source mutation occurs. The output is private research material; do not commit it. This is a diagnostic, not a comprehensive detector or an automatic repair. Mixed encodings and unrecognized mappings require independent review.

### Encoding recovery (experimental)

Some PDFs render correctly but expose a consistently shifted Unicode text layer.
The `shifted-cjk-49ca-v1` detector tests one observed mapping, not a general
Chinese encoding detector. It does not use a language model or OCR to infer text.
Detection is heuristic: a match is a candidate, never proof of accuracy. The
conversion engine now also flags matching signatures and unexpected control
characters; it does not automatically apply the recovery in normal conversion.

For an existing **text-first** library, without rerunning PDF extraction or OCR:

```sh
pale-pdf-md encoding-scan /path/library -o /path/encoding-audit --expected 301
pale-pdf-md encoding-review /path/library --pdf-root /path/pdfs \
  -o /path/encoding-review --limit 40 --seed 2026
```

Review the sampled original PDF images and corresponding recovered Markdown
listed in `INDEX.md`. Sampling prioritizes coverage across documents, then
additional pages within documents; it is not a global accuracy estimate. Some
documents may not be represented. Other suspected encoding failures require
separate investigation. Only after reviewing the candidates, explicitly choose
one or more `--approve-document relative/name.pdf` options, or use
`--apply-candidates` to accept the heuristic for every matching page:

```sh
pale-pdf-md encoding-repair /path/library --pdf-root /path/pdfs \
  -o /path/repaired-library --expected 301 --apply-candidates
pale-pdf-md verify /path/repaired-library --pdf-root /path/pdfs --expected 301
```

The destination must be new and disjoint from both inputs, outside likely iCloud
locations. It needs space for another text-first library and a 5 GiB reserve.
The exporter preserves the original compressed page records (including OCR),
original PDF hashes, parent manifests and per-page repair logs. Only matching,
explicitly selected pages are replaced; other Markdown sections are copied
unchanged. The original input library is never modified or deleted. Output
`encoding-repair-report.json` distinguishes candidates, applied pages and other
suspects. Verification checks hashes, page order, ancestry, and replay of
repaired candidate sections, not whether the PDF visually agrees. Re-rendering
retains applied candidates. For new input PDFs, use normal `convert` first.
Repeated repair exports must start from the original library, not a previously
repaired export. The current feature does not fix arbitrary font maps, mixed
encodings, OCR mistakes, or lost glyphs.

### Text quality diagnostics (read-only)

Run `pale-pdf-md quality-audit LIBRARY --pdf-root PDF_ROOT -o NEW_LOCAL_DIR --expected 301 --per-group 6 --limit 72 --seed 2026` on a native, compact or encoding-repaired library. Replace the example document count with your own. Output must be new, outside the library, PDF source and potentially synced Desktop/Documents/iCloud directories. The command reads existing records, checks their hashes and current Markdown hashes, and does not run OCR or rewrite either input. Original PDF hashes and full document verification are checked for sampled documents; use `verify` separately for all originals.

`report.json` separates the historical `other_suspect` population (exactly the encoding-repair detector's logic) from additional signals, including C1 controls, empty native text and layout/OCR flags. Known shifted-CJK candidates and applied repairs are counted separately. `legacy_primary_counts` are mutually exclusive; `signal_counts_including_overlaps` can double-count pages. `legacy_signature_counts` groups matching sets of signals, not proven common causes. Marker-only pages can be legitimate Greek or Latin text. `partial_shift_signature` is only a line-level hypothesis, never an automatic repair. Script ranges are approximate diagnostics, not language identification. `findings.jsonl` provides page-level counts and source references without reproducing complete text. `INDEX.md` links original images, current Markdown and raw records for bounded, seeded, document-diverse samples. Samples are diagnostic, not an accuracy estimate. No unknown mapping is automatically applied. Audit outputs contain private source excerpts; do not publish them with the tool.

### Expanded encoding diagnostics (experimental)

`pale-pdf-md extended-encoding-review LIBRARY --pdf-root PDFS -o NEW_REVIEW_DIR --expected N`

Expands the observed shifted-font hypothesis to additional punctuation and ASCII
characters. It scans immutable page records, excludes old recovery candidates,
and exports a bounded, seeded sample of original page images, candidate text,
current Markdown and raw records. It does not change either input, rerun OCR,
or certify a candidate. Whitespace and glyphs lost during extraction cannot be
reconstructed reliably from these records alone. The existing v1 repair policy
and its verification remain unchanged. Do not treat the extended mapping as a
universal decoder for legitimate multilingual documents.

### Diagnose lost glyphs before extended encoding repair

`pale-pdf-md glyph-probe LIBRARY --pdf-root PDF_ROOT --review EXTENDED_REVIEW -o NEW_LOCAL_DIRECTORY`

This read-only diagnostic revisits the selected pages in an extended review,
plus up to three unresolved pages and one legacy candidate per affected source.
It records untrimmed rawdict characters (including synthetic-space markers),
texttrace glyph IDs and positions, and font resource names. Preview text is a
hypothesis, not a transcription; explicit spaces remain ambiguous. In particular,
Python `strip()` can delete U+001C (the encoded digit 9 in the observed shifted
font), so applying a candidate to saved lines alone can silently lose numbers.
No OCR is performed and no library file is changed. New original-page images
are generated only for additional samples. Keep probe output private.

### Source-backed glyph recovery (experimental)

`pale-pdf-md glyph-recover ORIGINAL_LIBRARY --pdf-root PDF_ROOT --probe GLYPH_PROBE -o NEW_LIBRARY --expected N --apply-candidates`

Use the **original compact library**, not a previous repair export. The probe
must be the local output of `glyph-probe`. The command checks source hashes and
matches the exact sampled font resource within each target PDF, then reads
untrimmed raw character records directly from those PDFs. Explicit spaces and
synthetic spaces are distinguished; unsupported characters, mixed fonts and weak
signatures are rejected. Visually checked punctuation equivalents are normalized
without claiming exact original Unicode identity. No OCR is run. Other PDFs
are copied without re-extracting their pages. Candidate pages use literal lines
rather than aggressive paragraph reconstruction. Original records are copied
unchanged; compressed glyph evidence and ancestry accompany the new Markdown.
`verify` checks the new library, including deterministic regeneration of each
recovered section from its evidence. It does not independently verify each glyph
against its rendered image. `render` refuses glyph-derived documents until it
supports this format. Rejected pages keep baseline text; compare `legacy_unresolved`
before switching from a prior repair export. No input is deleted or overwritten.

### Unknown glyph atlas (experimental)

`pale-pdf-md glyph-atlas GLYPH_LIBRARY --pdf-root PDF_ROOT --probe GLYPH_PROBE -o NEW_LOCAL_DIRECTORY`

Reproduce the unresolved reason counts from `glyph-recover` without reprocessing
accepted pages. Group unknown code points by document and audited font resource,
render up to two glyph and line crops from distinct pages per group, and sample
other rejection reasons separately. Open `INDEX.html` locally. Counts overlap
across characters; no candidate mapping is automatically approved. Does not
modify the library or PDFs, and does not run OCR. Keep the atlas private unless
you have permission to distribute the underlying document excerpts.

### Atlas-backed glyph recovery (experimental, versioned)

After generating and visually reviewing a glyph atlas, use the **original compact**
 library as input. The optional `--atlas` selects a separate v2 policy containing
46 visually supported additional glyph equivalents. Only groups present for the
same exact probed font resource are enabled. Existing v1 manifests continue to
verify with their original decoder. The atlas is trusted local review input;
its metadata is not a signed attestation of visual verification. Unicode width
and visually indistinguishable variants may be normalized to the chosen equivalents.

```sh
pale-pdf-md glyph-recover ORIGINAL_COMPACT --pdf-root ORIGINAL_PDFS \
  --probe GLYPH_PROBE --atlas GLYPH_ATLAS -o NEW_LIBRARY --apply-candidates
pale-pdf-md verify NEW_LIBRARY --pdf-root ORIGINAL_PDFS
```

No OCR is run. Unknown or weak pages remain unchanged from the original compact
baseline, and are counted separately. Do not delete previous libraries until
independent verification and comparison of recovery counts are complete. This
policy is not a general font decoder, and the atlas generator still targets v1
unresolved pages. Do not commit private atlas data or PDFs.

### Residual font mapping audit (experimental)

After an atlas-backed export, inspect the remaining rejected pages directly
against the embedded font's Unicode `cmap` subtables and PyMuPDF glyph trace.
Install the optional fontTools dependency, then run:

```sh
python -m pip install -e '.[font]'
pale-pdf-md font-map-audit ATLAS_LIBRARY --pdf-root ORIGINAL_PDFS \
  --probe GLYPH_PROBE -o NEW_AUDIT_DIRECTORY --per-reason 2
```

The audit reproduces the saved residual reasons, checks a spread of previously
accepted pages as anchors, reports raw character / glyph-ID agreement, missing
or ambiguous cmap entries, exact and normalized-only agreement, and conflicts.
A unique cmap entry is a **candidate**, not proof of original text. Embedded
subset fonts may contain no Unicode cmap at all. The diagnostic previews of
weak pages intentionally bypass acceptance thresholds and are not approved
transcriptions. No font binaries are written or distributed. No OCR is run,
and no library or PDF is modified. Only share the report or private sample
materials intentionally; never commit them to a public repository.

### Font identity fallback (experimental)

If the audit identifies a single previously reviewed Identity-H resource with
no ToUnicode or Unicode cmap, it can support a narrowly scoped fallback for
threshold-rejected pages. Starting from the **original compact** library:

```sh
pale-pdf-md glyph-recover BASE_LIBRARY --pdf-root ORIGINAL_PDFS \
  --probe GLYPH_PROBE --atlas GLYPH_ATLAS --font-audit FONT_MAP_AUDIT \
  -o NEW_LIBRARY --expected DOCUMENT_COUNT --apply-candidates
```

This explicitly opts into candidate recovery, not certified transcription.
The font digest and multiple accepted anchors are checked against the source
before recovery. Only already suspicious pages rejected for weak signature,
weak context or short length can use the fallback. Every explicit raw
character must match one visible glyph ID at the same position in both
extraction views; missing, extra, duplicate or unknown glyphs are refused.
No new Unicode mappings are inferred. Existing Atlas-accepted pages retain
identical Markdown. The new policy records raw and trace evidence for each
fallback page and replays it during `verify`; source PDF hashes are also
checked if `--pdf-root` is supplied. Stored evidence replay is not a fresh
visual comparison or independent proof of the intended Unicode. Original
libraries and PDFs remain untouched; unresolved pages retain baseline text.

### Residual OCR candidates (experimental)

After an identity recovery export, use `residual-ocr` to inventory unresolved pages and run Tesseract only on the unresolved encoding suspects in the targeted documents. It reads the recovery evidence, reconciles the exact page IDs and totals with the report, checks the targeted source PDFs, and does not edit the input library. The additional diagnostic counts for other documents are separate and are not verified errors.

```sh
pale-pdf-md residual-ocr "$HOME/LocalLibrary/Markdown Library Identity" \
  --pdf-root /path/to/pdfs -o "$HOME/LocalLibrary/Residual OCR" \
  --expected 301 --workers 4 --dpi 250 --lang chi_sim+eng --sample-limit 20
```

Tesseract and the requested language packs must be installed. `--inventory-only` skips OCR entirely. The tool uses a bounded queue of page images and limits each OCR subprocess to one OpenMP thread. PyMuPDF rendering stays on the main thread. The report includes failed and empty OCR results; it does not treat nonempty OCR as correct. `candidates.jsonl` contains unapproved candidates and partial glyph text where available. `INDEX.md` links up to the requested number of saved original images, baseline sections and candidate text files. The remaining renderings are temporary in-memory data, not permanent assets. No automatic replacement or approval is performed. This experimental command requires a new output directory; interrupted runs do not yet resume at page level. Candidate text and sample files are private research data, not repository fixtures.

### Residual reading candidate export

`residual-fuse IDENTITY_LIBRARY --pdf-root PDF_ROOT --ocr RESIDUAL_OCR_DIR -o NEW_LIBRARY --expected N --apply-candidates` creates a separate candidate reading library. It does not rerun OCR. It verifies the original source and page section hashes and rechecks partial glyph correspondence against the source. Already recovered sections are unchanged. For pages with verified partial glyph evidence, only explicit, source-scoped visual mappings supplied with `--visual-map MAP.json` replace unknown markers. OCR single-character context alignment and cross-page agreement are recorded as suggestions, not automatically applied. For pages without partial glyph evidence, the existing OCR candidate is displayed with a visible unverified label. Original page data and prior Markdown sections are retained; `verify` checks that prior Markdown can be reconstructed byte for byte. The new library is a candidate reading export, not an assertion of transcription accuracy.

Visual map schema: `{"schema":"pale-residual-visual-map-1","mappings":[{"source":"example.pdf","source_sha256":"<source SHA-256>","page":1,"codepoint":"0103","value":"—"}]}`. Supply only mappings actually reviewed against original images. Mapping approval is an editorial judgment, not something a file checksum can establish. No private documents or mapping files should be committed to the public repository. Existing `render` does not support the derived glyph/fusion format.

### Remaining library quality (experimental)

After the residual fusion export, review the rest of the library in one pass:

```sh
pale-pdf-md remaining-quality FUSION_LIBRARY --pdf-root ORIGINAL_PDFS \
  -o NEW_REVIEW_DIRECTORY --expected DOCUMENT_COUNT --workers 8 --dpi 250
```

The five-document recovery cohort (or the actual cohort recorded in the parent
report) is excluded. This command counts diagnostic signals with overlaps,
collects private-use, replacement and suspicious control character crops by
source and font resource candidates, and records page-to-group associations.
It retries OCR only for previously failed/empty OCR or pages without native
text and without an existing OCR candidate. Uniform rendered pages are reported
separately, not certified blank. OCR is page-parallel with a bounded queue;
existing text and source files are never replaced. Font names and candidate
resource lists are not proof of a unique mapping. Layout signals are counted,
not repaired. Review `INDEX.html`, `report.json`, `glyph-pages.jsonl` and
`ocr-candidates.jsonl` locally; these outputs may contain private source text.
Only share them intentionally. Tesseract language packs are required.

### Plain Markdown reading export

Keep the validated Fusion library as the evidence archive. To make a separate,
plain Markdown tree for reading or Obsidian, use the existing remaining-quality
review with explicit, locally chosen symbol decisions:

```sh
pale-pdf-md reading-export FUSION_LIBRARY --pdf-root ORIGINAL_PDFS \
  --review REMAINING_QUALITY -o READING_LIBRARY
pale-pdf-md reading-verify READING_LIBRARY
```

Optional repeatable `--map GROUP=CHAR` decisions refer to the review's group
labels. `--blank-group GROUP` requires fontTools (`pip install -e '.[font]'`)
and an empty TrueType outline with positive advance, matching the page trace
and every possible font resource. It substitutes a space, not deletion.
Mappings are restricted to the reviewed source/page/font groups, and only
applied when the raw and Markdown character counts match. Mixed OCR pages and
ambiguous groups are left unchanged. No OCR candidates are automatically used.
`Notes/` contains the reading documents; the sibling `reading-report.json` and
`changes.jsonl` preserve source hashes, group decisions and page hashes.
`reading-verify` checks note hashes, inventory and physical page sequence;
it is not a transcription accuracy check. The export is not a native evidence
library and does not replace the original `verify` workflow. It does not
reflow paragraphs or discard physical page references.

### Continuous reading (batch derivative)

After creating the page-oriented reading export, generate a separate continuous
reading tree with:

```sh
pale-pdf-md continuous-export READING_LIBRARY --pdf-root ORIGINAL_PDFS \
  -o CONTINUOUS_LIBRARY --expected 301
pale-pdf-md continuous-verify CONTINUOUS_LIBRARY
```

`Notes/` contains the reading Markdown, and `Index/` contains physical page to
1-based paragraph mappings and the original PDF outline. Generated page headings
and duplicate OCR layers are omitted from reading notes; the original evidence
remains untouched. Native text is preferred. Local OCR suggestions require
neighbor agreement and remain explicitly marked; OCR-only pages are marked too.
Cross-page joining is conservative and uses layout and text-boundary evidence.
Source repetitions, uncertain layout and unknown glyphs are not silently erased.
This is not a claim of transcription accuracy; complex tables, genuine headings,
visual assets and large-file splitting still need further layout work. The
continuous verification checks output inventory and indexes, not semantic accuracy.

### Publish a continuous reading library for Obsidian

```sh
pale-pdf-md publish-reading CONTINUOUS_LIBRARY -o PUBLISHED_LIBRARY \
  --expected 301 --max-chars 120000
pale-pdf-md publication-verify PUBLISHED_LIBRARY
```

No PDF or OCR access is needed. Open `PUBLISHED_LIBRARY/Notes` as a separate
Obsidian vault and start at `00-阅读目录.md`. Short notes are copied verbatim;
long notes are split at existing paragraph boundaries, preferably near a
source PDF bookmark when its page starts a fresh paragraph. The character
limit is a target for Markdown body characters, not bytes; oversized single
paragraphs are not cut. The original note filename becomes a volume index,
and neighboring volumes have relative navigation links. Bookmark links point
only to the containing volume, not necessarily the exact paragraph. The
sibling `Index/` and `publication-report.json` retain physical page-to-paragraph
mappings and volume ranges. Empty or image-only pages without text are retained
in the index but may not appear in a volume's displayed page range. No chapter
names are invented. No new image assets or table reconstruction are performed.

Verification reconstructs the exact continuous note from the body ranges in
all volumes and compares its digest to the input note. It verifies structural
preservation, not transcription quality. Publish to a new directory; all source
libraries remain intact. For optional reading typography, copy
`extras/obsidian/pale-reading.css` into the new vault's `.obsidian/snippets/`
and enable it in Appearance → CSS snippets. The snippet affects reading view
in that vault, not the text. Appearance depends on the active theme.

### Illustrated publication and unified reading command (experimental)

For a previously published reading library, retain selected visual regions without
re-running OCR or text extraction:

```sh
pale-pdf-md illustrate /path/to/published --pdf-root /path/to/pdfs \
  -o /path/to/illustrated --dpi 160 --max-gib 4
pale-pdf-md illustration-verify /path/to/illustrated
```

The new library preserves the publication's text reconstruction, adds linked
per-document image appendices, and records the physical page, bounding box and
reading-volume target. The PDF crop includes overlapping visible text. Embedded
rasters are rendered to JPEG (quality 88); vector clusters to PNG. Images smaller
than 64 source pixels on either axis, regions below 28 points on either axis or
1.5% of page area, and near-full-page graphics with over 80 native characters
are not selected. This heuristic may omit small figures, scans with hidden text,
borderless tables and isolated vector diagrams. It does not extract table cells
or automatically place illustrations in the middle of prose. Identical rendered
assets are shared by content hash. The default 4 GiB budget is for images only;
exceeding it aborts the new export rather than silently skipping figures. Use a
new output directory; the published input remains unchanged.

For new PDFs, the standard text-first, continuous reading and publication stages
can be run with one command (one file or a directory):

```sh
pale-pdf-md convert-reading /path/to/pdfs -o ~/LocalLibrary/MyReading \
  --ocr auto --workers 4 --visuals
```

`--visuals` is optional; omit it for a text-only publication. The evidence library
is saved separately at `<output>-evidence` unless `--evidence` is supplied. Existing
complete text-first evidence is reused without extraction or OCR. If extraction
was interrupted, resume the original `convert` command with the same options and
that evidence destination before retrying. Reviewed font repairs and residual
fusion already present in reused evidence are retained, but this command does not
invent source-specific mapping approvals or run the review-based recovery stages.
For an existing normalized reading library, use `continuous-export`,
`publish-reading` and `illustrate` to preserve the prior normalization decisions.
