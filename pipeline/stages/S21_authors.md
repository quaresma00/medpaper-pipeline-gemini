# S21 - Collect authors and administrative statements

Declaration names/order follow the chosen journal's explicit requirements; where silent,
use the relevant medical convention and already-read comparator papers, not a universal
engineering template. Do not invent administrative facts or unrequested disclosures.

## Purpose
Collect user-owned authorship and compliance facts only after the scientific manuscript has
been assembled, independently reviewed, user-reviewed and matched to a journal.

## This stage needs the user
Reuse already supplied facts (including any combined S20 reply or reusable `~/.gemini/medpaper_author_profile.json` imported via `uv run python tools/manuscript/author_block.py profile`) and pause ONLY if journal-required items remain missing; once validated, save reusable team defaults with `author_block.py profile --save`. Keep
`00_input/author_info.json` as the single administrative source for every consuming file.
Ask for the exact author order and names, affiliations, ORCIDs, corresponding-author
details, funding/grants and conflicts only when missing. Derive supported ethics/consent and
data availability from the existing source/design governance assessment; ask only unresolved facts.
Collect journal-required missing
acknowledgements, CRediT roles, preprint and prior presentation. Never invent author-owned facts or institutional decisions.

Write the response faithfully to `project/00_input/author_info.json` (each author object with `name`, `affiliations`, and `orcid` or `orcid_absent_reason`; `corresponding` with `name`, `email`, and contact `address`/`phone`), which serves as the **single source of truth**:
- Run `uv run python tools/manuscript/author_block.py sync`:
  - **Non-blinded journal (default)**: `build_docx.py` renders the complete author block (title, authors, affiliations, corresponding author + contact, ORCID) directly on page 1 of `manuscript.docx`. A separate `08_submission/integration/title_page.md` is generated **only** when the official guidelines explicitly require a separate title-page upload (`separate_title_page.status = "required"` with verified quote), from the exact same `author_info.json` source.
  - **Double-blind journal (`blinded_main_manuscript = true`)**: `manuscript.docx` stays strictly anonymous and `author_block.py sync` writes `08_submission/integration/title_page.md` from `author_info.json`, automatically rendering confirmed title-page declarations (both inline `Label: text` and structured `# Acknowledgements` + `# Declarations` subsections covering `funding`, `conflicts_of_interest` / `competing_interests`, `ethics_approval`, `consent_to_participate`, `consent_for_publication`, `availability_of_data_and_material` / `data_availability`, `code_availability`, `author_contributions`, `acknowledgements`, `running_title`, URL-scheme stripping, and optional `title_page_declarations_style` / `title_page_labels` / `title_page_statements`) while preserving manuscript count lines (`Word count`, `Number of references`, `Keywords`).
- Create `project/08_submission/integration/statements.md` headed `Declarations and Statements`, containing
  user-supplied facts, the exact sections required by the selected journal, and the verified
  master abbreviation list when consolidation is triggered.

If the chosen journal requires administrative declarations in the manuscript file, merge them
into the integration manuscript's existing Declarations and Statements section between Discussion and References;
otherwise package administrative facts separately. Keep the centralized Abbreviations subsection
in the manuscript, and respect author blinding for administrative content. Do not move Keywords,
References or Figure legends, or duplicate the Declarations and Statements heading.

Read the official title-page instructions or journal template to determine whether a reference
count must appear. Inspect and synchronize the count with the distinct Pandoc citekeys actually
used in the journal integration manuscript:
```
uv run python tools/manuscript/reference_count.py show
uv run python tools/manuscript/reference_count.py sync
```
Normal `sync` updates an existing field but does not invent an optional field. Use `sync --add`
only when the official guide requires a title-page reference count. The 45--60-paper literature
library is a research resource, not the number to report on the title page.

Preserve the verified abbreviation list prepared at S17. Reconcile any later additions
across figure legends, table captions and finished workbooks. When there are more than eight
unique defined terms or a local list exceeds 50 words, keep `## Abbreviations` under
`# Declarations and Statements`, define every term once, remove all repeated
`Abbreviations:` blocks from integration legends/captions and the journal-specific table-building copy, regenerate and
visually check affected workbooks, and insert the Declarations and Statements section
between Discussion and References in `08_submission/integration/full_manuscript.md`. If the journal explicitly
requires local definitions, retain them only when `target_journal.json` records
`abbreviation_placement=local_required` and the official rule URL.

## Outputs
- `00_input/author_info.json`
- `08_submission/integration/title_page.md` (optional: generated by `author_block.py sync` only for double-blind journals or non-blinded journals whose official guidelines explicitly mandate a separate title page)
- `08_submission/integration/statements.md`

## Hard rules
- Never invent an author, affiliation, ORCID, email, ethics number, funding source or
  contribution.
- Do not alter the selected scientific title merely to accommodate the title page.
- Do not write author or journal-administrative material into the frozen `07_manuscript`
  sources; this stage owns only the derived integration copy.
- Do not draft or insert an AI-use disclosure unless the user explicitly requested that
  exact content.
- If the title page reports a reference count, it must equal the number of distinct citekeys
  actually used in `08_submission/integration/full_manuscript.md`, never the size of
  `library.json` or `refs.bib`.
- Do not use the literal down-arrow character or manual line breaks as visible layout marks.

## Close
```
uv run python tools/wf.py check
uv run python tools/wf.py advance --note "author/admin facts supplied; title page and required statements assembled; missing user-owned fields=<none or list>"
```

