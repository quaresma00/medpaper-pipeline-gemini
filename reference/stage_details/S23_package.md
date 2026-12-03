# S23 - Build and visually verify the submission package

Read `reference/source-aligned-validation.md`. Declare each real composed `build_entrypoint`
and all `source_files`; managed builders supply actual receipts. Freeze sources, build,
repair necessary layout, run `build_docx.py finalize`, render the resulting final bytes, then
bind the content baseline/portal fields. Never capture a new baseline after a failed build.
For separate main/supplementary legend uploads declare `legend_scope` and use that scope
in both builder and manifest audit. Office lock files, previews and evidence are not uploads.

## Purpose
Produce the exact files required by the chosen journal. All uploadable prose is delivered
as Word, with deterministic typography and no residual Pandoc/Word theme defects. This stage
builds the package; S24 runs the independent reader/editor/compliance package audit and
the user's final content/format review.

## Procedure
Read `reference/content-aware-amendments.md`. Prefer deterministic staged builds. A local
`integration/csl_patch.json` changes only the derived CSL; test SAME real official-example
records with `csl_check.py`, never alter verified reference metadata to get a style match.
If the journal actually requires a Word reporting checklist, `checklist_docx.py` renders
its real item/location rows with fixed widths and no internal paths. Do not create one otherwise.
Use `preview.py` for a complete overview of Word-exported PDF pages; retain real detailed QA.
Check double-blind supplements and document metadata, not only the main manuscript.

1. Freeze the journal-required item list from `guidelines_extract.md`; do not add generic
   extras. Write the journal-specific cover letter source outside the bundle at
   `project/08_submission/cover_letter.md`.
2. Before building the title page, synchronize any existing reference-count field with the
   distinct citekeys actually used in `08_submission/integration/full_manuscript.md`:
```
uv run python tools/manuscript/reference_count.py sync
```
   Use `sync --add` only when the official title-page instructions require that field. Do not
   derive it from the candidate literature-library size.
3. Build every prose upload with `tools/manuscript/build_docx.py` (pass `--csl` using a bundled style under `reference/csl/` — e.g. `vancouver-brackets`, `vancouver`, `vancouver-superscript`, `ama`, `nature`, `thelancet`, `elsevier-vancouver`, `apa` via `build_docx.py list-csl` — or a journal-supplied `.csl`, plus optional `integration/csl_patch.json`). For non-blinded journals, `manuscript.docx` automatically receives the single-source author block on page 1 from `00_input/author_info.json` and main tables are appended one per page after `# References` via `--tables-json`; build a separate `title_page.docx` **only** when double-blind or explicitly mandated by a verified official guideline quote:
```
uv run python tools/manuscript/build_docx.py build --kind manuscript --input project/08_submission/integration/full_manuscript.md --output project/08_submission/bundle/manuscript.docx --style-config project/08_submission/docx_style.json --bibliography project/06_refs/refs.bib --csl <journal.csl> --tables-json project/08_submission/integration/main_tables.json
# Only when double-blind or explicitly required by verified official guidelines:
uv run python tools/manuscript/build_docx.py build --kind title_page --input project/08_submission/integration/title_page.md --output project/08_submission/bundle/title_page.docx --style-config project/08_submission/docx_style.json
uv run python tools/manuscript/build_docx.py build --kind cover_letter --input project/08_submission/cover_letter.md --output project/08_submission/bundle/cover_letter.docx --style-config project/08_submission/docx_style.json
```
   If supplementary Methods exists, build it (or the journal-mandated combined supplement)
   as `.docx`. Convert every other narrative upload to `.docx`; do not leave cover letters,
   methods supplements or declarations as Markdown in the bundle. A journal-supplied fixed
   form may remain in the exact PDF/XLSX/DOCX format the journal requires.
4. The builder applies journal-specified size and spacing, with the recorded fallback only
   where the guide is silent. It forces all text black, removes hyperlinks, uses one
   font family throughout, and maps Markdown section headings to the Normal-based
   `SectionHeading` paragraph style. Across every Word XML part it removes `outlineLvl`,
   `keepNext`, `keepLines` and `pageBreakBefore`; visible headings therefore have neither a
   collapsible hierarchy marker nor the left-side black-square control indicator.
   It also converts Shift+Enter/text-wrapping controls to ordinary paragraphs and rejects the
   literal down-arrow character. Use blank lines for paragraph boundaries in Markdown and
   natural wrapping within paragraphs; never pad layout with manual line breaks.
5. Confirm manuscript order: Abstract then Keywords; explicit References heading before
   the bibliography; concise Figure legends starting on a new page as the final section (main-figure
   legends ONLY — never include `Figure S*` / supplementary figure legends in the main manuscript).
   There must be exactly one `Figure legends` section title, exactly one heading per main figure,
   and the legend body must not repeat `Figure N` immediately after its heading. Build separate
   figure legend Word files only when the journal explicitly asks, but the main legends always
   remain in the manuscript.
6. Follow medical-journal display placement & supplemental naming defaults unless an official guideline quote explicitly mandates otherwise:
   - Upload main figures as separate files (`manuscript.docx` contains NO embedded images, only main `# Figure legends` on a fresh page after `# References`); place main tables on separate pages after `# References` in `manuscript.docx`.
   - Compile ALL planned supplementary figures together with their complete `Figure S*` legends into ONE unified `.docx` or `.pdf` file using `uv run python tools/figures/build_supp_figures.py --output project/08_submission/bundle/Supplemental_File_<N>_Supplementary_Figures.docx` (or `.pdf`).
   - Name every supplemental upload `Supplemental_File_<N>_<Specific_Description>.<ext>` (e.g. `Supplemental_File_1_Supplementary_Methods.docx`, `Supplemental_File_2_Supplementary_Tables.xlsx`, `Supplemental_File_3_Supplementary_Figures.docx`), numbered sequentially 1..K without gaps; never use terse names such as `ESM1`. Latest upload files are automatically mirrored into `08_submission/<Journal Name>/`.
   Never omit the supplementary file. Supplementary Methods must contain prose only and no
   Markdown horizontal rules. Put every supplementary table in the separate three-line
   workbook under `04_tables/supplementary/` and deliver it in the selected journal's required
   table format (native three-line Word when required, otherwise XLSX); the
   supplementary-Methods DOCX audit rejects embedded Word tables. Write
   `08_submission/evidence/SUBMISSION_CHECKLIST.md` and `bundle/manifest.json`;
   every bundle upload is listed with its role, exact guideline rule and `source_files`
   dependency list. Keep renders and backstage QA outside the upload folder.
7. After all affected DOCX files are final, derive portal text/counts from them:
```
uv run python tools/manuscript/submission_fields.py
```
   This reads the final DOCX and unified administrative facts; it does not use Markdown word
   counts. Check any journal-specific Word/portal counting convention before confirmation.
   Run the structural Word audit:
```
uv run python tools/manuscript/build_docx.py audit --manifest project/08_submission/bundle/manifest.json --style-config project/08_submission/docx_style.json
```
8. Read `reference/efficient-quality.md`. For a feedback batch, record the build scope with
   `tools/rework.py build`; default to at most two full build cycles, then targeted correction.
   Render every new/changed final DOCX with Microsoft Word (or PDF/image export + `read_file` inspection) and inspect
   the title/abstract, heading transitions, first/last pages, references, figure legends,
   tables, symbols, page breaks and missing glyphs. Fix the source or builder and rebuild
   only affected files.
9. After visual corrections are complete and the manifest and all DOCX files are final, bind
   their visible text to this legitimate S23 build:
```
uv run python tools/package_content.py capture --project project
```
   When S23 is being rerun after a source-routed correction, use `--replace`. Capture is refused
   outside S23. This baseline permits later Word layout edits while detecting any direct text
   edit or an upstream source change that was not rebuilt.
10. Write `submission_qc.md` with `Rendered files inspected`, `Citation and cross-reference
   checks`, `Typography and hyperlinks`, `Tables and figures`, `Defects resolved`. Record
   `submission_files_visually_confirmed YES`, then clean temporary/orphaned files.
11. Run `tools/submission_qc.py measure` on final files. It updates only its marked measured
    block in the internal evidence checklist, preserving manual visual findings. Run the same
    receipt verification at S24; unchanged file/rule hashes reuse real measurements.
    Read `reference/review-rounds-and-word-tables.md` for native Word table sheets/ranges,
    per-table orientation, continuous page numbers and truthful reading-copy handoffs.

## Outputs
At handoff list portal-only tasks separately: actual upload slots/article type, coauthor
approvals, unresolved user-owned compliance items and final Submit. Never mark these done
merely because local files exist; never draft an AI-use disclosure without the exact request.

- A journal-requested reporting checklist only if explicitly required in the sourced upload
  list; complete that specific current form from actual integration content, with truthful
  locations/inapplicability. Otherwise create no reporting checklist. This is separate from
  the small internal SUBMISSION_CHECKLIST.md used to hand off the actual upload files.
- `08_submission/cover_letter.md`
- `08_submission/evidence/SUBMISSION_CHECKLIST.md`
- `08_submission/portal_fields.json`
- `08_submission/bundle/manifest.json`
- `08_submission/package_content_baseline.json`
- `08_submission/submission_qc.md`
- the journal-required Word, figure, table and supplementary upload files

## Hard rules
- Pipeline-authored bundle-facing narrative files are DOCX, never Markdown; journal-supplied
  fixed forms retain their mandated non-Markdown format.
- All text is black; no external hyperlinks; no Aptos/theme-font leakage when the selected
  font is Times New Roman; no outline numbering, `outlineLvl`, `keepNext`, `keepLines`,
  `pageBreakBefore`, paragraph-border residue or collapsible heading level in any Word XML.
- `References` and `Figure legends` must be visible in the manuscript.
- Any title-page reference count must equal the distinct citations actually used in the
  journal integration manuscript; both the Markdown source and generated Word title page are checked.
- Figure legends only identify and decode the display; they do not restate result direction
  or numerical findings. Crowded abbreviation lists appear once under `Declarations and
  Statements > Abbreviations`, unless an explicitly sourced journal rule requires them local.
- Never invent reviewer contact information or an AI-use disclosure.
- Do not infer final user approval from this build/QA stage. Present the complete package at
  S24 and preserve any user edits made there.
- Never recapture the visible-text baseline merely to accept a content edit made directly in
  Word. Route content changes to their source; use the baseline only to permit format-only edits.
- Every journal-adapted narrative upload is built from `08_submission/integration/`. Never
  rebuild from or modify the frozen `07_manuscript` master for this journal's package.

## Close
Inspect actual references/numbering, each main/supp legend, declarations, clinical labels/units, and upload association on rendered Word pages before presenting the finished package at S24.

```
uv run python tools/wf.py check
uv run python tools/wf.py advance --note "submission package built and visually verified; Word typography/link/heading audit passed; ready for user package review"
```

