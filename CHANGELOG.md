# Changelog

## 0.3.0

- First stable release of the local reading workflow: `convert-reading`, `verify-reading`, and `doctor`.
- The checked-in synthetic two-page example reproduces an indexed Markdown publication and now runs in CI.
- Converter behavior and existing evidence formats are unchanged from beta 2. OCR accuracy and exact page layout are not guaranteed.

## 0.3.0b2 (beta 2)

- Use SPDX license metadata supported by current setuptools. The license remains AGPL-3.0-only and the wheel includes LICENSE.
- No changes to conversion, OCR, evidence formats or existing libraries.

## 0.3.0b1 (beta 1)

- Consolidate continuous reading, volume navigation, image supplements and the unified reading pipeline.
- Add `doctor` for local OCR dependency diagnostics and `verify-reading` for publication verification.
- Validate pipeline parameters and OCR language packs before extraction; report pipeline stages and check disk reserve.
- Introduce a concise quick start; retain historical advanced workflows in `docs/advanced.md`.
- Preserve prior evidence formats and explicit review decisions. No automatic new glyph approvals.

## 0.2.0 (candidate)

- Text-first conversion directly to gzip JSONL and Markdown; optional full page snapshots.
- Temporary OCR rasters, OCR character/empty/failure counters, completion-order progress and extraction heartbeat.
- Local default destination, conservative cloud-path guard, periodic disk reserve check.
- Independent verification for native and legacy compact libraries; scan, inspect, report, render and stratified audit commands.
- Preserve existing v0.1.0 history and migration tool. Existing libraries are not automatically modified.
- File-level parallelism remains; page checkpoints and better reading-order/OCR algorithms deferred.

## 0.1.0

- Initial native text, OCR, full page snapshots, manifests and file-level batch conversion.
- Experimental compact export added after the initial tag.

### Experimental encoding repair (unreleased)
- Flag shifted-CJK candidates and suspicious control characters during conversion.
- Add encoding-review for source-image candidate comparisons and explicit opt-in
  encoding-repair for independent text-first exports; keep original records.
- Verify derived repair manifests and replay candidate Markdown; preserve
  repairs when re-rendering saved records.

## Unreleased — Text quality diagnostics

- Add read-only `quality-audit` for native, compact and repaired libraries, with legacy count reconciliation, explicit signal combinations, document-level summaries, Unicode codepoint profiles and bounded source-diverse visual samples.
- Keep known shift repairs separate; distinguish additional OCR/layout signals from historical encoding suspects. No automatic corrections or OCR. Preserve existing files and fail if the destination exists.

- Add experimental, read-only `extended-encoding-review` with additional observed punctuation and ASCII offsets, per-document sample reservoirs, and no changes to the v1 repair policy.

- Add read-only glyph probe for original PDF character evidence and targeted
  unresolved/legacy samples. Do not apply extended candidates until losses due
  to whitespace normalization and font mapping are understood.

### Experimental source-backed glyph recovery

- Read untrimmed rawdict characters for exact probed font resources; preserve edge controls and explicit encoded equals signs.
- Extend visually supported punctuation mapping; reject weak, mixed or unknown pages.
- Export a separate full candidate library with compressed recovery evidence and independent verification, retaining original compact records.

### Experimental atlas-backed recovery

- Add 46 visually reviewed glyph equivalents, enabled only for matching atlas and
  probe font-resource groups; ambiguous rules remain unhandled.
- Preserve v1 decoding and verification; persist the selected v2 character policy
  in derived manifests and replay it during verification.
- Test both legacy and atlas exports, compact/native ancestry, exact resource
  scope, and candidate replay. No changes to default conversion or OCR.

### Experimental residual font mapping audit

- Add optional fontTools dependency and `font-map-audit` to inspect embedded
  Unicode cmap tables without exporting font binaries.
- Match raw characters to glyph trace positions; report aliases, missing
  mappings, conflicts, and agreement with the prior scoped recovery rules.
- Reproduce atlas residual counts, generate explicitly unapproved previews,
  and sample by document and rejection reason. No acceptance thresholds or
  existing conversion/recovery policies are changed.

- Add opt-in source-font identity fallback to `glyph-recover --font-audit`.
  Recheck embedded font digest and accepted anchor pages, require bijective
  raw-character/visible-glyph alignment, preserve previous Atlas Markdown,
  store replayable evidence, and refuse unknown characters. No OCR or
  automatic modification of an existing library.

### Residual OCR (experimental)
- Reconcile residual page inventory against the identity recovery evidence and report.
- Generate bounded parallel page-level Tesseract candidates, with failures and empty output explicitly reported.
- Preserve current library and original PDFs; retain sampled comparison images only.
- Separate remaining encoding and additional quality signals outside targeted documents.

- Add conservative residual candidate reading export, source-scoped visual mappings, exact-context OCR suggestions (not automatically applied), and independent reconstruction of parent Markdown for verification.

- Add experimental `remaining-quality` to inventory the non-target cohort,
  group unusual glyph evidence by source/font resource candidates, and retry
  missing or failed OCR without modifying a Fusion library. Distinguish uniform
  renderings from OCR results; retain unapproved candidates and page associations.

### Unreleased — Reading publication
- Export a verified continuous library into a navigable, paragraph-bounded
  reading tree; prefer valid PDF bookmarks for split locations.
- Preserve small notes verbatim, retain source page indexes, and verify exact
  reconstruction of each original continuous note from volume bodies.
- Add optional Obsidian reading-view CSS snippet; no source text changes,
  OCR reruns, or PDF access required.

### Illustrated publication and standard pipeline (unreleased)
- Select substantial raster and vector regions; link per-document figure appendices to reading volumes.
- Preserve continuous note reconstruction, deduplicate rendered assets, bound the image budget.
- Add `convert-reading` for new PDFs or verified complete text-first evidence; human-reviewed mapping decisions stay opt-in.
