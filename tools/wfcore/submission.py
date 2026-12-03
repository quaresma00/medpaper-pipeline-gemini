"""Derive portal text and counts from final DOCX, never from draft Markdown."""
from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .packagefreeze import _safe_path, _sha256
from .readiness import atomic_json, load

REQUIREMENTS = "08_submission/submission_requirements.json"
PORTAL = "08_submission/portal_fields.json"
MANIFEST = "08_submission/bundle/manifest.json"
AUTHOR_FACTS = "00_input/author_info.json"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
SECTIONS = ("Abstract", "Impact statements", "Highlights", "Key points", "Keywords",
            "Introduction", "Aim", "Methods", "Ethics approval", "Results", "Discussion",
            "Conclusion", "Declarations and Statements", "References", "Figure legends")
ALIASES = {"method": "Methods", "materials and methods": "Methods", "patients and methods": "Methods",
           "statistical methods": "Methods", "conclusions": "Conclusion",
           "aims": "Aim", "objective": "Aim", "objectives": "Aim",
           "ethics": "Ethics approval", "ethical approval": "Ethics approval",
           "impact statement": "Impact statements", "highlight": "Highlights", "key point": "Key points",
           "declarations": "Declarations and Statements", "statements": "Declarations and Statements",
           "statements and declarations": "Declarations and Statements"}
NON_ABSTRACT_SUBSECTIONS = {"Impact statements", "Highlights", "Key points"}
INLINE_DISPLAY_STYLES = {"ImageCaption", "CaptionedFigure"}


def word_count(text: str) -> int:
    """Document-text tokenizer; the method is explicit, not claimed as Word's UI count."""
    return len(re.findall(r"\b\w+(?:[’'\-]\w+)*\b", text, re.UNICODE))


def docx_sections(path: Path, aliases: dict | None = None) -> tuple[str, dict[str, str], str]:
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    if root.find(f".//{W}del") is not None or root.find(f".//{W}ins") is not None:
        raise ValueError("final DOCX still contains tracked changes; resolve them before portal extraction")
    headings = {name.casefold(): name for name in SECTIONS}
    headings.update(ALIASES)
    headings.update(aliases or {})
    section, title, collected = "front", "", {}
    # Preserve full visible text (including tables and captions) for all_visible diagnostics.
    all_text = [
        t for p in root.iter(W + "p")
        if (t := "".join(node.text or "" for node in p.iter(W + "t")).strip())
    ]
    explicit = any((n.get(W+"name","").startswith("medpaper_section_") for n in root.iter(W+"bookmarkStart")))
    styled = any(n.get(W+"val","") in {"Heading1","SectionHeading"} for n in root.iter(W+"pStyle"))
    # Traverse only top-level body paragraphs so <w:tbl> cell text never inflates body section counts.
    body = root.find(W + "body")
    paragraphs = [child for child in body if child.tag == W + "p"] if body is not None else list(root.iter(W + "p"))
    for paragraph in paragraphs:
        text = "".join(node.text or "" for node in paragraph.iter(W + "t")).strip()
        if not text:
            continue
        markers = [n.get(W+"name","") for n in paragraph.iter(W+"bookmarkStart")]
        pstyle = paragraph.find(W+"pPr/"+W+"pStyle")
        style_id = pstyle.get(W+"val","") if pstyle is not None else ""
        # Exclude inline figure captions and embedded table titles/footnotes from narrative section counts.
        if style_id in INLINE_DISPLAY_STYLES or any(n.startswith("medpaper_tblnote_") for n in markers):
            continue
        normalized = re.sub(r"^\d+(?:\.\d+)*[. ]*", "", text).strip().rstrip(":").casefold()
        structural = (any(n.startswith("medpaper_section_") for n in markers) if explicit else
                      style_id in {"Heading1","SectionHeading"} if styled else True)
        mapped = headings.get(normalized)
        if mapped and (
            (section in {"Abstract", "Keywords"} and mapped in NON_ABSTRACT_SUBSECTIONS)
            or (structural and (explicit or section != "Abstract" or mapped in ("Keywords", "Introduction") or mapped in NON_ABSTRACT_SUBSECTIONS))
        ):
            section = mapped
            collected.setdefault(section, [])
            continue
        if not title and section == "front":
            title = text
        if re.match(r"(?i)^key\s*words?\s*:", text):
            collected["Keywords"] = [re.sub(r"(?i)^key\s*words?\s*:\s*", "", text)]
            section = "Keywords"
            continue
        collected.setdefault(section, []).append(text)
    return title, {key: "\n".join(value) for key, value in collected.items()}, "\n".join(all_text)


def docx_top_level_headings(path: Path) -> tuple[list[str], list[str]]:
    """Extract (h1_headings, h2_headings) from a DOCX, distinguishing normalized H1 bookmarks from H2 subheadings."""
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    body = root.find(W + "body")
    paragraphs = [child for child in body if child.tag == W + "p"] if body is not None else list(root.iter(W + "p"))
    explicit = any((n.get(W + "name", "").startswith("medpaper_section_") for n in root.iter(W + "bookmarkStart")))
    h1: list[str] = []
    h2: list[str] = []
    for paragraph in paragraphs:
        text = "".join(node.text or "" for node in paragraph.iter(W + "t")).strip()
        if not text:
            continue
        markers = [n.get(W + "name", "") for n in paragraph.iter(W + "bookmarkStart")]
        pstyle = paragraph.find(W + "pPr/" + W + "pStyle")
        style_id = pstyle.get(W + "val", "") if pstyle is not None else ""
        if any(n.startswith("medpaper_section_") for n in markers) or (not explicit and style_id == "Heading1"):
            h1.append(text)
        elif style_id in {"Heading2", "Heading3"} or (explicit and style_id == "SectionHeading"):
            h2.append(text)
    return h1, h2


def build_portal(project: Path) -> dict:
    from .journalcontext import guard
    guard(project)
    from .journalrules import limits,compare
    requirements,rules = limits(project)
    manifest = load(project, MANIFEST)
    manuscripts = [row for row in manifest.get("items", []) if row.get("role") == "manuscript" and row.get("upload", True) is not False]
    if len(manuscripts) != 1:
        raise ValueError("portal extraction needs exactly one final manuscript DOCX")
    rel, manuscript = _safe_path(project, manuscripts[0]["file"])
    if manuscript.suffix.lower() != ".docx":
        raise ValueError("portal source must be the final DOCX")
    from .journalspec import aliases, load as journal_profile
    section_aliases = {label.casefold(): key for key, label in aliases(journal_profile(project)).items()}
    section_aliases.update(requirements.get("section_aliases", {}))
    title, sections, full_text = docx_sections(manuscript, section_aliases)
    if not title or not sections.get("Abstract"):
        raise ValueError("final manuscript needs a title before an explicit Abstract heading")
    rule = requirements.get("word_count", {})
    include = rule.get("include_sections")
    if not isinstance(include, list) or not include or not rule.get("source"):
        raise ValueError("official word-count scope and source must be set at S20")
    missing = [name for name in include if name not in sections]
    if missing:
        raise ValueError("word-count sections missing from final DOCX: " + ", ".join(missing))
    counts = {name: word_count(text) for name, text in sections.items()}
    main_words = sum(counts[name] for name in include)
    abstract_words = counts.get("Abstract", 0)
    section_shares = (
        {name: round(counts[name] / main_words * 100.0, 1) for name in include}
        if main_words > 0 else {}
    )
    errors = compare({"main":main_words,"abstract":abstract_words},rules)
    if errors:
        raise ValueError("final DOCX: "+"; ".join(errors))
    facts = load(project, AUTHOR_FACTS)
    required_admin = ("authors", "affiliations", "corresponding", "funding", "conflicts",
                      "ethics_approval", "data_availability")
    if any(key not in facts or facts[key] in (None, "", [], {}) for key in required_admin):
        raise ValueError("administrative facts are incomplete; collect them together at S21")
    inputs = {rel: _sha256(manuscript), REQUIREMENTS: _sha256(project / REQUIREMENTS),
              AUTHOR_FACTS: _sha256(project / AUTHOR_FACTS), MANIFEST: _sha256(project / MANIFEST)}
    payload = {
        "schema_version": 1, "source_hashes": inputs,
        "title": title, "abstract": sections["Abstract"],
        "keywords": [part.strip() for part in re.split(r"[,;\n]", sections.get("Keywords", "")) if part.strip()],
        "article_type": requirements.get("article_type"),
        "word_counts": {"method": "final DOCX visible-text Unicode words; hyphenated words count as one; main section headings, embedded tables, table captions/footnotes, and inline figure captions excluded from section counts; structured abstract subheading text included",
                        "main": main_words, "abstract": abstract_words, "all_visible": word_count(full_text),
                        "sections": counts, "section_shares_pct": section_shares, "included_sections": include, "rule_source": rule["source"]},
        "administrative_facts": {key: facts[key] for key in required_admin},
        "uploads": [{"role": item["role"], "file": item["file"]} for item in manifest["items"]
                    if item.get("upload", True)],
    }
    from .journalrules import advisories
    warnings = list(advisories({"main": main_words, "abstract": abstract_words}, rules))
    intro_words = counts.get("Introduction", 0) + counts.get("Aim", 0)
    if main_words > 0 and "Introduction" in counts:
        intro_share = intro_words / main_words * 100.0
        art_type = str(requirements.get("article_type") or "").casefold()
        is_short_genre = any(tok in art_type for tok in ("brief", "short", "letter", "correspondence", "case"))
        min_intro = 200 if is_short_genre else 350
        if intro_words < min_intro or intro_share < 10.0:
            warnings.append(
                f"Section balance warning: Introduction (+Aim) is {intro_words} words ({intro_share:.1f}% of {main_words} main words; "
                f"recommended >= {min_intro} words and >= 10.0%). Do not meet main-text word caps by stripping Introduction; "
                "move redundant methodological/secondary details to Supplementary Methods / Online Resources instead."
            )
        sci_master = project / "07_manuscript/full_manuscript.md"
        if sci_master.is_file():
            from .checks.polish import _canonical_section_counts
            sci_counts = _canonical_section_counts(sci_master.read_text(encoding="utf-8", errors="replace"))
            sci_intro = sci_counts.get("introduction", 0) + sci_counts.get("aim", 0)
            if sci_intro >= 150 and intro_words < sci_intro * 0.70:
                drop_pct = (1.0 - intro_words / sci_intro) * 100.0
                warnings.append(
                    f"Introduction shrank by {drop_pct:.1f}% vs S19 scientific master ({sci_intro} -> {intro_words} words; >30% threshold); "
                    "restore background/gap depth and offload Methods/Results detail to Supplementary Methods / Online Resources."
                )
    if warnings:
        payload["advisories"] = warnings
    discrepancies = [
        "Verify online portal abstract character/word counter directly on submission: web forms sometimes count subheadings or spaces differently from DOCX.",
        "Check Title Page vs blinded Manuscript separation in the portal file-role dropdown even if static guide HTML omits upload slot details.",
        "Confirm individual figure file slots (TIFF/EPS/PDF vs embedded preview) and Highlights/Key Points text boxes in the live submission wizard.",
        "Verify co-author ORCID authentication links and mandatory ICMJE/COI portal questionnaires before final Submit.",
    ]
    target_path = project / "08_submission/target_journal.json"
    target_doc = json.loads(target_path.read_text(encoding="utf-8")) if target_path.is_file() else {}
    portal_hint = " ".join(str(target_doc.get(k, "")) for k in ("submission_system", "portal_url", "guidelines_url", "publisher")).casefold()
    if "scholarone" in portal_hint or "manuscriptcentral" in portal_hint:
        discrepancies.append("ScholarOne UI check: separate Title Page is routinely required as 'Title Page not for review', and web forms collect short/running title + attributes directly.")
    elif "editorialmanager" in portal_hint or "elsevier" in portal_hint:
        discrepancies.append("Editorial Manager UI check: generated PDF proof merges uploaded files automatically; inspect built PDF order, editable vs PDF tables, and mandatory Highlights/Graphical Abstract fields.")
    elif "frontiers" in portal_hint:
        discrepancies.append("Frontiers UI check: loop profile/ORCID email matching is strict at submission; verify section/specialty selection and interactive abstract fields.")
    payload["portal_discrepancies_and_warnings"] = discrepancies
    return payload


def verify_portal(project: Path) -> list[str]:
    try:
        saved, current = load(project, PORTAL), build_portal(project)
        if saved != current:
            return ["portal fields/counts are stale; rerun tools/manuscript/submission_fields.py"]
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        return [str(exc)]
    return []


def write_portal(project: Path) -> dict:
    payload = build_portal(project)
    atomic_json(project / PORTAL, payload)
    from .packagefreeze import sync_journal_package_dir
    try:
        sync_journal_package_dir(project)
    except (OSError, ValueError):
        pass
    return payload
