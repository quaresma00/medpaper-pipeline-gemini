"""Single-source author block rendering and placement verification (v1.28+).

Rules enforced:
1. Non-blinded journals (default): the main manuscript first page directly carries the
   complete author block (title, authors, affiliations, corresponding author + contact
   details, ORCID) rendered from ``00_input/author_info.json``.
2. A separate ``title_page.docx`` is produced for a non-blinded journal ONLY when the
   official journal guidelines explicitly require a separate title-page upload (backed by a
   verified verbatim guideline quote). When both exist, both render from the exact same
   ``00_input/author_info.json`` source so they cannot diverge.
3. Double-blind journals (``blinded_main_manuscript == true``): the main manuscript stays
   anonymous and author information appears ONLY in the separate ``title_page.docx``.
"""
from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .guides import normalize as _norm_ws
from .packagefreeze import _safe_path

AUTHOR_REL = "00_input/author_info.json"
TARGET_REL = "08_submission/target_journal.json"
REQ_REL = "08_submission/submission_requirements.json"
TITLE_PAGE_MD_REL = "08_submission/integration/title_page.md"
INTEGRATION_MS_REL = "08_submission/integration/full_manuscript.md"
MASTER_TITLE_REL = "07_manuscript/title.md"
MANIFEST_REL = "08_submission/bundle/manifest.json"


def default_profile_path() -> Path:
    import os
    override = os.environ.get("MEDPAPER_AUTHOR_PROFILE", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".gemini" / "medpaper_author_profile.json").resolve()


def sync_author_profile(
    project: Path,
    *,
    profile_path: Path | None = None,
    save_to_profile: bool = False,
    overwrite_project: bool = False,
) -> tuple[int, dict]:
    """Import reusable author/affiliation/ORCID/funding defaults from profile or save current author_info to profile."""
    prof = (profile_path or default_profile_path()).expanduser().resolve()
    proj_author = project / AUTHOR_REL
    if save_to_profile:
        if not proj_author.is_file():
            return 2, {"error": f"missing {AUTHOR_REL} to save"}
        data = json.loads(proj_author.read_text(encoding="utf-8"))
        errs = validate_author_info(data, strict=True)
        if errs:
            return 2, {"error": "; ".join(errs)}
        prof.parent.mkdir(parents=True, exist_ok=True)
        from .readiness import atomic_json
        # Strip study-specific ethics/trial registration numbers while keeping reusable team identity & funding defaults
        reusable = {
            k: v for k, v in data.items()
            if k in {
                "authors", "affiliations", "corresponding", "funding",
                "conflicts_of_interest", "declarations_of_interest", "competing_interests",
                "acknowledgements", "acknowledgments", "code_availability",
            }
        }
        atomic_json(prof, reusable)
        return 0, {"mode": "saved_profile", "profile": str(prof), "authors": len(reusable.get("authors", []))}

    if not prof.is_file():
        return 2, {"error": f"author profile not found at {prof}"}
    preset = json.loads(prof.read_text(encoding="utf-8"))
    if not isinstance(preset, dict):
        return 2, {"error": f"invalid JSON object in {prof}"}

    existing = {}
    if proj_author.is_file():
        if not overwrite_project:
            existing = json.loads(proj_author.read_text(encoding="utf-8"))
    merged = {**preset, **existing} if (existing and not overwrite_project) else dict(preset)
    proj_author.parent.mkdir(parents=True, exist_ok=True)
    from .readiness import atomic_json
    from .revision import guard_outputs
    guard_outputs(project, [proj_author])
    atomic_json(proj_author, merged)
    errs = validate_author_info(merged, strict=False)
    return (0 if not errs else 2), {
        "mode": "imported_profile",
        "profile": str(prof),
        "destination": AUTHOR_REL,
        "validation_warnings": errs,
    }


def missing_intake_checklist(project: Path) -> list[str]:
    """Return concise bullet items still needed from the user so S20 and S21 can be answered in one turn."""
    proj_author = project / AUTHOR_REL
    prof = default_profile_path()
    source_obj: dict = {}
    source_tag = "none"
    if proj_author.is_file():
        try:
            source_obj = json.loads(proj_author.read_text(encoding="utf-8"))
            source_tag = AUTHOR_REL
        except (OSError, json.JSONDecodeError):
            source_obj = {}
    elif prof.is_file():
        try:
            source_obj = json.loads(prof.read_text(encoding="utf-8"))
            source_tag = f"preset ({prof.name})"
        except (OSError, json.JSONDecodeError):
            source_obj = {}

    items: list[str] = []
    errs = validate_author_info(source_obj, strict=True) if source_obj else ["missing all author/affiliation/ORCID/corresponding fields"]
    if errs:
        items.append(f"Authors, institutional affiliations, corresponding email/address, and lead ORCID (status from {source_tag}: {'; '.join(errs[:3])})")
    else:
        names = [a.get("name", "?") for a in source_obj.get("authors", []) if isinstance(a, dict)]
        items.append(f"Confirm or adjust pre-filled author order from {source_tag}: {', '.join(names)}")
    if not str(source_obj.get("funding", "")).strip():
        items.append("Funding / grant number(s) (or confirm 'None')")
    if not str(source_obj.get("conflicts_of_interest", "")).strip():
        items.append("Conflicts of interest declaration (or confirm 'None declared')")
    items.append("Study-specific CRediT author contributions & institutional ethics approval number (if applicable)")
    return items

ORCID_RE = re.compile(r"^(?:https?://orcid\.org/)?(\d{4}-\d{4}-\d{4}-\d{3}[\dX])$", re.I)
EMAIL_SIMPLE_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}


def verify_sourced_clause(project: Path, clause: object, label: str) -> list[str]:
    """Verify an explicit official-guideline override against captured guide text."""
    if not isinstance(clause, dict):
        return [f"{label}: override must be an object citing the official guideline passage"]
    quote = _norm_ws(str(clause.get("quote", "")))
    locator = str(clause.get("locator", "")).strip()
    if len(quote) < 15 or re.search(r"<|>|\btodo\b|\btbd\b", quote, re.I):
        return [f"{label}: provide a verbatim official guideline quote (>= 15 chars), never an AI assumption"]
    if len(locator) < 3:
        return [f"{label}: provide the exact guideline section/page locator"]

    from . import journalcontext as jc
    if jc.enabled(project):
        try:
            ctx = jc.current(project)
        except (OSError, ValueError, KeyError) as exc:
            return [f"{label}: journal context unreadable ({exc})"]
        source_id = str(clause.get("source_id", "")).strip()
        if not source_id or source_id not in ctx.get("sources", {}):
            return [f"{label}: source_id must reference a captured source in journal_context.json"]
        try:
            _, text_path = _safe_path(project, ctx["sources"][source_id]["text"])
            captured = _norm_ws(text_path.read_text(encoding="utf-8", errors="replace")).casefold()
        except (OSError, ValueError, KeyError) as exc:
            return [f"{label}: captured guideline text unreadable ({exc})"]
        if quote.casefold() not in captured:
            return [f"{label}: verbatim quote was not found in captured official source '{source_id}'"]
        return []

    source = str(clause.get("source", "")).strip()
    target_path = project / TARGET_REL
    if target_path.is_file():
        try:
            guide_url = str(json.loads(target_path.read_text(encoding="utf-8")).get("guidelines_url", "")).strip()
        except (OSError, json.JSONDecodeError):
            guide_url = ""
        if guide_url and guide_url not in source:
            return [f"{label}: source must include target_journal.json guidelines_url ({guide_url})"]
    elif len(source) < 12:
        return [f"{label}: source must cite the official journal instructions URL"]

    extract_path = project / "08_submission/guidelines_extract.md"
    if extract_path.is_file():
        extract_text = _norm_ws(extract_path.read_text(encoding="utf-8", errors="replace")).casefold()
        if quote.casefold() not in extract_text:
            return [f"{label}: verbatim quote must appear in 08_submission/guidelines_extract.md"]
    return []


def is_blinded(project: Path) -> bool:
    path = project / TARGET_REL
    if not path.is_file():
        return False
    try:
        target = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return bool(target.get("blinded_main_manuscript") is True)


def title_page_policy(project: Path) -> tuple[bool, bool, list[str]]:
    """Return (manuscript_has_authors, needs_separate_title_page, policy_problems)."""
    blinded = is_blinded(project)
    req_path = project / REQ_REL
    req = {}
    if req_path.is_file():
        try:
            req = json.loads(req_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return (not blinded), blinded, [f"{REQ_REL}: invalid JSON ({exc})"]

    problems: list[str] = []
    roles = [str(r).strip().casefold() for r in req.get("required_upload_roles", []) if str(r).strip()]
    sep = req.get("separate_title_page")

    if blinded:
        if req and roles and "title_page" not in roles:
            problems.append("double-blind journal requires 'title_page' in submission_requirements.json required_upload_roles")
        if isinstance(sep, dict) and str(sep.get("status", "")).casefold() in {"forbidden", "not_required"}:
            problems.append("double-blind journal cannot disable separate_title_page")
        return False, True, problems

    # Non-blinded journal: main manuscript carries full author info on page 1.
    explicit_separate = False
    if isinstance(sep, dict):
        status = str(sep.get("status", "unspecified")).strip().casefold()
        if status == "required":
            explicit_separate = True
            problems.extend(verify_sourced_clause(project, sep, "separate_title_page"))
        elif status not in {"unspecified", "not_required", "none", "false"}:
            problems.append("separate_title_page.status must be 'required' (with official quote) or 'unspecified'/'not_required'")
    elif sep is True:
        problems.append("separate_title_page cannot be a bare boolean true; provide {status: 'required', source_id/source, locator, quote}")

    if "title_page" in roles and not explicit_separate:
        problems.append(
            "non-blinded journal lists 'title_page' in required_upload_roles without a verified "
            "separate_title_page={status: 'required', quote: ...} rule from the official guidelines"
        )
    if explicit_separate and roles and "title_page" not in roles:
        problems.append("separate_title_page is required by the journal but 'title_page' is missing from required_upload_roles")
    return True, explicit_separate, problems


def expected_narrative_roles(project: Path) -> list[str]:
    """Expected narrative DOCX upload roles when checking manifest completeness."""
    req_path = project / REQ_REL
    if not req_path.is_file():
        # Legacy standalone fixture without submission_requirements.json
        return ["manuscript", "cover_letter"]
    try:
        req = json.loads(req_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ["manuscript", "cover_letter"]
    _, needs_sep, _ = title_page_policy(project)
    configured = [str(r).strip().casefold() for r in req.get("required_upload_roles", []) if str(r).strip()]
    if configured:
        return configured
    base = ["manuscript", "cover_letter"]
    if needs_sep:
        base.insert(1, "title_page")
    return base


def _normalize_orcid(raw: object) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    match = ORCID_RE.match(text)
    return match.group(1).upper() if match else "__INVALID__"


def validate_author_info(facts: object, *, strict: bool = True) -> list[str]:
    """Validate structured 00_input/author_info.json for single-source rendering."""
    if not isinstance(facts, dict):
        return ["00_input/author_info.json must be a JSON object"]
    problems: list[str] = []

    raw_affs = facts.get("affiliations")
    aff_map: dict[str, str] = {}
    if isinstance(raw_affs, list) and raw_affs:
        for idx, entry in enumerate(raw_affs, start=1):
            if isinstance(entry, dict):
                key = str(entry.get("id", idx)).strip()
                label = str(entry.get("name") or entry.get("department") or entry.get("institution") or entry.get("text") or "").strip()
            else:
                key = str(idx)
                label = str(entry).strip()
            if not label:
                problems.append(f"affiliations[{idx}] is empty")
            else:
                aff_map[key] = label
    elif isinstance(raw_affs, dict) and raw_affs:
        for key, val in raw_affs.items():
            label = str(val).strip()
            if not label:
                problems.append(f"affiliations[{key}] is empty")
            else:
                aff_map[str(key).strip()] = label
    else:
        problems.append("affiliations must be a non-empty list or numbered map")

    authors = facts.get("authors")
    if not isinstance(authors, list) or not authors:
        problems.append("authors must be a non-empty list")
        authors = []

    any_orcid = False
    author_names: set[str] = set()
    for idx, author in enumerate(authors, start=1):
        if isinstance(author, str):
            if strict:
                problems.append(
                    f"authors[{idx}] ({author!r}): in v1.28+, each author must be an object with "
                    "name, affiliations, and orcid (or null with orcid_absent_reason)"
                )
            elif author.strip():
                author_names.add(author.strip().casefold())
            continue
        if not isinstance(author, dict):
            problems.append(f"authors[{idx}] must be an object")
            continue
        name = str(author.get("name") or author.get("full_name") or "").strip()
        if len(name) < 2:
            problems.append(f"authors[{idx}] is missing a valid author name")
        else:
            author_names.add(name.casefold())
        aff_refs = author.get("affiliations", author.get("affiliation"))
        if isinstance(aff_refs, (int, str)):
            aff_refs = [aff_refs]
        if not isinstance(aff_refs, list) or not aff_refs:
            problems.append(f"authors[{idx}] ({name or '?'}) must reference at least one affiliation")
        elif aff_map:
            aff_values_cf = {v.casefold(): k for k, v in aff_map.items()}
            for ref in aff_refs:
                sref = str(ref).strip()
                if sref not in aff_map and sref.casefold() not in aff_values_cf:
                    problems.append(f"authors[{idx}] ({name or '?'}): unknown affiliation reference {ref!r}")
        if strict:
            if "orcid" not in author:
                problems.append(f"authors[{idx}] ({name or '?'}) must include 'orcid' (0000-000X-XXXX-XXXX, or null with orcid_absent_reason)")
            else:
                norm = _normalize_orcid(author.get("orcid"))
                if norm == "__INVALID__":
                    problems.append(f"authors[{idx}] ({name or '?'}): invalid ORCID {author.get('orcid')!r} (expected 0000-000X-XXXX-XXXX)")
                elif norm:
                    any_orcid = True
                elif len(str(author.get("orcid_absent_reason", "")).strip()) < 10:
                    problems.append(f"authors[{idx}] ({name or '?'}): null/empty orcid requires 'orcid_absent_reason'")

    corr = facts.get("corresponding")
    corr_list = corr if isinstance(corr, list) else ([corr] if isinstance(corr, dict) else [])
    if not corr_list:
        problems.append("corresponding must be an object (or non-empty list) with name, email, and contact/address")
    for idx, item in enumerate(corr_list, start=1):
        if not isinstance(item, dict):
            problems.append(f"corresponding[{idx}] must be an object")
            continue
        cname = str(item.get("name") or "").strip()
        email = str(item.get("email") or "").strip()
        addr = str(item.get("address") or item.get("contact") or item.get("institution") or "").strip()
        phone = str(item.get("phone") or item.get("tel") or item.get("telephone") or "").strip()
        phone_fmt = phone if re.match(r"^(?:tel|phone)\b", phone, re.I) else (f"Tel: {phone}" if phone else "")
        contact = f"{addr}; {phone_fmt}" if (addr and phone_fmt and phone not in addr) else (addr or phone_fmt)
        if len(cname) < 2:
            problems.append("corresponding author name is missing")
        elif author_names and cname.casefold() not in author_names:
            problems.append(f"corresponding author {cname!r} does not match any entry in authors")
        if not EMAIL_SIMPLE_RE.match(email):
            problems.append(f"corresponding author email is missing or invalid: {email!r}")
        if strict and len(contact) < 6:
            problems.append("corresponding author must include contact details ('address', 'contact', or 'phone')")
        if "orcid" in item and item.get("orcid") is not None:
            norm = _normalize_orcid(item.get("orcid"))
            if norm == "__INVALID__":
                problems.append(f"corresponding author has invalid ORCID: {item.get('orcid')!r}")
            elif norm:
                any_orcid = True

    if strict and authors and not any_orcid:
        problems.append("at least one author (typically the corresponding/lead author) must provide a valid ORCID iD")
    return problems


def structured_author_ready(project: Path) -> bool:
    path = project / AUTHOR_REL
    if not path.is_file():
        return False
    try:
        facts = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return not validate_author_info(facts, strict=False)


def resolve_manuscript_title(project: Path, manuscript_path: Path | None = None) -> str:
    candidates = [p for p in (manuscript_path, project / INTEGRATION_MS_REL, project / "07_manuscript/full_manuscript.md", project / MASTER_TITLE_REL) if p is not None and p.is_file()]
    for path in candidates:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if stripped.startswith("# ") and not stripped.startswith("## "):
                return stripped[2:].strip()
    raise ValueError("cannot resolve manuscript title from integration/full_manuscript.md or title.md")


def render_author_lines(project: Path) -> list[str]:
    """Render deterministic author-block paragraphs from 00_input/author_info.json."""
    path = project / AUTHOR_REL
    if not path.is_file():
        raise FileNotFoundError(f"missing {AUTHOR_REL}")
    facts = json.loads(path.read_text(encoding="utf-8"))
    errors = validate_author_info(facts, strict=False)
    if errors:
        raise ValueError("; ".join(errors))

    raw_affs = facts["affiliations"]
    ordered_affs: list[tuple[str, str]] = []
    if isinstance(raw_affs, list):
        for idx, entry in enumerate(raw_affs, start=1):
            if isinstance(entry, dict):
                key = str(entry.get("id", idx)).strip()
                label = str(entry.get("name") or entry.get("department") or entry.get("institution") or entry.get("text") or "").strip()
            else:
                key = str(idx)
                label = str(entry).strip()
            ordered_affs.append((key, label))
    else:
        for key, val in raw_affs.items():
            ordered_affs.append((str(key).strip(), str(val).strip()))

    key_to_num = {key: str(i) for i, (key, _) in enumerate(ordered_affs, start=1)}
    text_to_num = {label.casefold(): str(i) for i, (_, label) in enumerate(ordered_affs, start=1)}

    corr = facts["corresponding"]
    corr_list = corr if isinstance(corr, list) else [corr]
    corr_names = {str(item.get("name", "")).strip().casefold() for item in corr_list if isinstance(item, dict)}

    author_tokens: list[str] = []
    orcid_tokens: list[str] = []
    seen_orcids: set[str] = set()
    for author in facts["authors"]:
        if isinstance(author, str):
            name = author.strip()
            star = "*" if name.casefold() in corr_names else ""
            author_tokens.append(f"{name}{star}")
            continue
        name = str(author.get("name") or author.get("full_name") or "").strip()
        degrees = str(author.get("degrees") or author.get("degree") or author.get("qualifications") or "").strip()
        aff_refs = author.get("affiliations", author.get("affiliation"))
        if isinstance(aff_refs, (int, str)):
            aff_refs = [aff_refs]
        nums: list[str] = []
        for ref in aff_refs or []:
            sref = str(ref).strip()
            mapped = key_to_num.get(sref) or text_to_num.get(sref.casefold()) or sref
            if mapped not in nums:
                nums.append(mapped)
        star = "*" if name.casefold() in corr_names else ""
        badge = f" [{','.join(nums)}]" if nums else ""
        display_name = f"{name}, {degrees}" if degrees else name
        author_tokens.append(f"{display_name}{badge}{star}")
        norm_orcid = _normalize_orcid(author.get("orcid"))
        if norm_orcid and norm_orcid != "__INVALID__" and name.casefold() not in seen_orcids:
            orcid_tokens.append(f"{name}, {norm_orcid}")
            seen_orcids.add(name.casefold())

    for item in corr_list:
        if isinstance(item, dict):
            cname = str(item.get("name", "")).strip()
            norm_orcid = _normalize_orcid(item.get("orcid"))
            if cname and norm_orcid and norm_orcid != "__INVALID__" and cname.casefold() not in seen_orcids:
                orcid_tokens.append(f"{cname}, {norm_orcid}")
                seen_orcids.add(cname.casefold())

    lines = [
        "Authors: " + ", ".join(author_tokens),
        "Affiliations: " + "; ".join(f"[{i}] {label}" for i, (_, label) in enumerate(ordered_affs, start=1)),
    ]
    corr_segments: list[str] = []
    for item in corr_list:
        cname = str(item.get("name", "")).strip()
        email = str(item.get("email", "")).strip()
        addr = str(item.get("address") or item.get("contact") or item.get("institution") or "").strip()
        phone = str(item.get("phone") or item.get("tel") or item.get("telephone") or "").strip()
        phone_fmt = phone if re.match(r"^(?:tel|phone)\b", phone, re.I) else (f"Tel: {phone}" if phone else "")
        contact = f"{addr}; {phone_fmt}" if (addr and phone_fmt and phone not in addr) else (addr or phone_fmt)
        seg = cname
        if contact:
            seg += f", {contact}"
        seg += f" (Email: {email})"
        corr_segments.append(seg)
    lines.append("Corresponding author: " + "; ".join(corr_segments))
    if orcid_tokens:
        lines.append("ORCID: " + "; ".join(orcid_tokens))
    return lines


_TITLE_PAGE_META_LINE_RE = re.compile(
    r"^\s*(?:"
    r"(?:number\s+of\s+references|reference\s+count|references)\s*:\s*\d+\b.*|"
    r"(?:(?:abstract|main(?:\s+text)?|text|manuscript|total)\s+)?word\s+count\b[^:\n]*:\s*\S.*|"
    r"(?:number\s+of\s+(?:tables?|figures?|supplementary\s+\w+)|tables?\s+and\s+figures?|display\s+items?)\s*:\s*\S.*|"
    r"keywords\s*:\s*\S.*|"
    r"article\s+type\s*:\s*\S.*"
    r")\s*$",
    re.I,
)

_STATEMENT_SPECS: tuple[tuple[str, tuple[str, ...], str | None], ...] = (
    ("author_contributions", ("author_contributions", "authors_contributions", "contributions", "credit_roles", "credit"), "Author contributions"),
    ("final_approval", ("final_approval", "author_approval"), "Author approval"),
    (
        "conflicts",
        ("declarations_of_interest", "competing_interests", "conflicts_of_interest", "conflict_of_interest", "conflicts", "disclosures"),
        None,
    ),
    ("funding", ("funding", "grants", "financial_support"), "Funding"),
    ("ethics", ("ethics_approval", "ethical_approval", "ethics", "irb_approval"), "Ethical approval"),
    ("consent_to_participate", ("consent_to_participate",), "Consent to participate"),
    ("consent_for_publication", ("consent_for_publication",), "Consent for publication"),
    ("consent", ("informed_consent", "patient_consent", "consent"), "Informed consent"),
    ("acknowledgements", ("acknowledgements", "acknowledgments"), "Acknowledgements"),
    (
        "data_availability",
        ("availability_of_data_and_material", "availability_of_data_and_materials", "data_and_materials_availability", "data_availability", "data_sharing"),
        None,
    ),
    ("code_availability", ("code_availability", "software_availability"), "Code availability"),
    ("registration", ("trial_registration", "clinical_trial_registration", "clinical_trial_number", "registration"), "Registration"),
    ("guarantor", ("guarantor",), "Guarantor"),
    ("prior_presentation", ("prior_presentation", "preprint"), "Prior presentation"),
)

_SECTIONED_DECLARATION_ORDER: tuple[str, ...] = (
    "funding",
    "conflicts",
    "ethics",
    "consent_to_participate",
    "consent_for_publication",
    "consent",
    "data_availability",
    "code_availability",
    "author_contributions",
    "final_approval",
    "registration",
    "guarantor",
    "prior_presentation",
)

_CONFLICT_KEY_LABELS = {
    "declarations_of_interest": "Declarations of interest",
    "competing_interests": "Competing interests",
    "disclosures": "Disclosures",
}

_DATA_AVAILABILITY_KEY_LABELS = {
    "availability_of_data_and_material": "Availability of data and material",
    "availability_of_data_and_materials": "Availability of data and materials",
    "data_and_materials_availability": "Availability of data and materials",
}


def sanitize_statement_urls(text: str) -> str:
    """Strip http(s):// URL schemes in administrative statements so Pandoc never emits active Word hyperlinks."""
    if not text or ("http://" not in text.casefold() and "https://" not in text.casefold()):
        return text
    cleaned = re.sub(r"<https?://([^>\s]+)>", r"\1", text, flags=re.I)

    def _strip_md_link(match: re.Match[str]) -> str:
        lbl = match.group(1).strip()
        raw_url = match.group(2).strip()
        bare_url = re.sub(r"^https?://", "", raw_url, flags=re.I)
        bare_lbl = re.sub(r"^https?://", "", lbl, flags=re.I)
        if bare_lbl.rstrip("/").casefold() == bare_url.rstrip("/").casefold():
            return bare_url
        return f"{lbl} ({bare_url})"

    cleaned = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", _strip_md_link, cleaned, flags=re.I)
    cleaned = re.sub(r"\bhttps?://(?=\S)", "", cleaned, flags=re.I)
    return _norm_ws(cleaned)


def _format_statement_value(raw: object) -> str:
    if raw is None or isinstance(raw, bool):
        return ""
    if isinstance(raw, str):
        return sanitize_statement_urls(_norm_ws(raw))
    if isinstance(raw, list):
        parts = [_format_statement_value(item) for item in raw]
        return "; ".join(p for p in parts if p)
    if isinstance(raw, dict):
        items = []
        for k, v in raw.items():
            if isinstance(v, list):
                fv = ", ".join(p for p in (_format_statement_value(x) for x in v) if p)
            else:
                fv = _format_statement_value(v)
            if fv:
                items.append(f"{str(k).strip()}: {fv}")
        return "; ".join(items)
    return sanitize_statement_urls(_norm_ws(str(raw)))


def _norm_typography(value: str) -> str:
    """Normalize Pandoc smart quotes/dashes for single-source DOCX text comparison without relaxing factual text."""
    trans = str.maketrans({
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u00a0": " ",
    })
    return _norm_ws(value.translate(trans).replace("--", "-"))


def _flatten_blocks_for_docx(blocks: list[str]) -> list[str]:
    """Expand Markdown blocks (including # / ## headings and multi-paragraph entries) into expected DOCX paragraphs."""
    flat: list[str] = []
    for block in blocks:
        for raw_line in str(block).splitlines():
            stripped = raw_line.strip()
            if not stripped:
                continue
            unheaded = re.sub(r"^#{1,6}\s+", "", stripped)
            norm = _norm_typography(unheaded)
            if norm:
                flat.append(norm)
    return flat


def _resolve_statement_label(
    slot: str,
    matched_key: str,
    default_lbl: str | None,
    custom_labels: dict[str, str],
    *,
    sectioned: bool,
) -> str:
    custom = custom_labels.get(slot) or custom_labels.get(matched_key.casefold())
    if custom:
        return custom
    if slot == "conflicts":
        return _CONFLICT_KEY_LABELS.get(matched_key, "Conflicts of interest")
    if slot == "data_availability":
        if matched_key in _DATA_AVAILABILITY_KEY_LABELS:
            return _DATA_AVAILABILITY_KEY_LABELS[matched_key]
        return "Availability of data and material" if sectioned else "Data availability"
    if slot == "ethics" and sectioned:
        return "Ethical approval" if matched_key == "ethical_approval" else "Ethics approval"
    if slot == "author_contributions" and matched_key == "authors_contributions":
        return "Authors' contributions"
    return default_lbl or slot.replace("_", " ").capitalize()


def render_title_page_extra_lines(project: Path) -> list[str]:
    """Render single-source title-page metadata and declarations from 00_input/author_info.json."""
    path = project / AUTHOR_REL
    if not path.is_file():
        return []
    facts = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(facts, dict):
        return []

    nested_stmts: dict = {}
    for sub_key in ("statements", "declarations"):
        sub = facts.get(sub_key)
        if isinstance(sub, dict):
            nested_stmts.update(sub)

    def _lookup(keys: tuple[str, ...]) -> tuple[str, str]:
        for k in keys:
            if k in facts:
                val = _format_statement_value(facts[k])
                if val:
                    return k, val
        for k in keys:
            if k in nested_stmts:
                val = _format_statement_value(nested_stmts[k])
                if val:
                    return k, val
        return "", ""

    custom_labels: dict[str, str] = {}
    decl_style: str | None = None
    decl_heading: str | None = None
    for cfg_rel in (TARGET_REL, REQ_REL):
        cfg_p = project / cfg_rel
        if cfg_p.is_file():
            try:
                cfg_doc = json.loads(cfg_p.read_text(encoding="utf-8"))
                if isinstance(cfg_doc.get("title_page_labels"), dict):
                    custom_labels.update({str(k).strip().casefold(): str(v).strip() for k, v in cfg_doc["title_page_labels"].items() if str(v).strip()})
                if cfg_doc.get("title_page_declarations_style"):
                    decl_style = str(cfg_doc["title_page_declarations_style"]).strip().casefold()
                if cfg_doc.get("title_page_declarations_heading"):
                    decl_heading = str(cfg_doc["title_page_declarations_heading"]).strip()
            except (OSError, json.JSONDecodeError):
                pass
    if isinstance(facts.get("title_page_labels"), dict):
        custom_labels.update({str(k).strip().casefold(): str(v).strip() for k, v in facts["title_page_labels"].items() if str(v).strip()})
    if facts.get("title_page_declarations_style"):
        decl_style = str(facts["title_page_declarations_style"]).strip().casefold()
    if facts.get("title_page_declarations_heading"):
        decl_heading = str(facts["title_page_declarations_heading"]).strip()

    sectioned_markers = (
        "consent_to_participate",
        "consent_for_publication",
        "code_availability",
        "availability_of_data_and_material",
        "availability_of_data_and_materials",
    )
    if decl_style in {"inline", "flat"}:
        sectioned = False
    elif decl_style in {"sectioned", "declarations_section", "headings", "structured"} or decl_heading:
        sectioned = True
    elif isinstance(facts.get("declarations"), dict) and bool(facts.get("declarations")):
        sectioned = True
    elif any((k in facts and _format_statement_value(facts[k])) or (k in nested_stmts and _format_statement_value(nested_stmts[k])) for k in sectioned_markers):
        sectioned = True
    else:
        sectioned = False

    stmt_policy = facts.get("title_page_statements")
    if stmt_policy is None:
        for cfg_rel in (REQ_REL, TARGET_REL):
            cfg_p = project / cfg_rel
            if cfg_p.is_file():
                try:
                    cfg_doc = json.loads(cfg_p.read_text(encoding="utf-8"))
                    if "title_page_statements" in cfg_doc:
                        stmt_policy = cfg_doc["title_page_statements"]
                        break
                except (OSError, json.JSONDecodeError):
                    pass

    extra: list[str] = []
    _, rt_val = _lookup(("running_title", "short_title", "running_head"))
    if rt_val:
        rt_label = custom_labels.get("running_title", "Running title")
        extra.append(f"{rt_label}: {rt_val}")

    explicit_list = isinstance(stmt_policy, list)
    include_slots: list[str] | None = None
    if stmt_policy is False or (isinstance(stmt_policy, str) and stmt_policy.strip().casefold() in {"none", "false", "off"}):
        include_slots = []
    elif explicit_list:
        alias_to_slot = {alias.casefold(): slot for slot, aliases, _ in _STATEMENT_SPECS for alias in (slot, *aliases)}
        include_slots = []
        for raw_s in stmt_policy:
            mapped = alias_to_slot.get(str(raw_s).strip().casefold())
            if mapped and mapped not in include_slots:
                include_slots.append(mapped)
    elif stmt_policy is True or (isinstance(stmt_policy, str) and stmt_policy.strip().casefold() in {"all", "true", "auto"}) or is_blinded(project):
        include_slots = [slot for slot, _, _ in _STATEMENT_SPECS]

    if include_slots:
        spec_by_slot = {slot: (aliases, default_lbl) for slot, aliases, default_lbl in _STATEMENT_SPECS}
        if sectioned:
            if "acknowledgements" in include_slots:
                ack_aliases, ack_default = spec_by_slot["acknowledgements"]
                ack_key, ack_val = _lookup(ack_aliases)
                if ack_val:
                    ack_lbl = _resolve_statement_label("acknowledgements", ack_key, ack_default, custom_labels, sectioned=True)
                    ack_clean = re.sub(rf"^{re.escape(ack_lbl)}\s*:\s*", "", ack_val, flags=re.I).strip() or ack_val
                    extra.append(f"# {ack_lbl}\n\n{ack_clean}")
            ordered_decl_slots = (
                [s for s in include_slots if s != "acknowledgements"]
                if explicit_list
                else [s for s in _SECTIONED_DECLARATION_ORDER if s in include_slots]
            )
            decl_blocks: list[str] = []
            for slot in ordered_decl_slots:
                if slot not in spec_by_slot:
                    continue
                aliases, default_lbl = spec_by_slot[slot]
                matched_key, val = _lookup(aliases)
                if not val:
                    continue
                label = _resolve_statement_label(slot, matched_key, default_lbl, custom_labels, sectioned=True)
                clean_val = re.sub(rf"^{re.escape(label)}\s*:\s*", "", val, flags=re.I).strip() or val
                decl_blocks.append(f"## {label}\n\n{clean_val}")
            if decl_blocks:
                top_decl = decl_heading or custom_labels.get("declarations_heading") or "Declarations"
                extra.append(f"# {top_decl}")
                extra.extend(decl_blocks)
        else:
            for slot in include_slots:
                if slot not in spec_by_slot:
                    continue
                aliases, default_lbl = spec_by_slot[slot]
                matched_key, val = _lookup(aliases)
                if not val:
                    continue
                label = _resolve_statement_label(slot, matched_key, default_lbl, custom_labels, sectioned=False)
                if re.match(rf"^{re.escape(label)}\s*:", val, re.I):
                    extra.append(val)
                else:
                    extra.append(f"{label}: {val}")

    raw_custom = facts.get("title_page_extra") or facts.get("title_page_lines")
    if isinstance(raw_custom, list):
        for entry in raw_custom:
            if isinstance(entry, str) and entry.strip():
                extra.append(sanitize_statement_urls(_norm_ws(entry)))
            elif isinstance(entry, dict):
                lbl = str(entry.get("label", "")).strip()
                val = _format_statement_value(entry.get("value"))
                if lbl and val:
                    extra.append(f"{lbl}: {val}")
                elif val:
                    extra.append(val)
    elif isinstance(raw_custom, dict):
        for lbl, raw_v in raw_custom.items():
            val = _format_statement_value(raw_v)
            if str(lbl).strip() and val:
                extra.append(f"{str(lbl).strip()}: {val}")

    return extra


def render_title_page_markdown(project: Path, *, preserve_ref_count: bool = True) -> str:
    """Build deterministic title_page.md from the same single source."""
    title = resolve_manuscript_title(project)
    lines = render_author_lines(project)
    extra_lines = render_title_page_extra_lines(project)
    preserved_meta: list[str] = []
    tp_path = project / TITLE_PAGE_MD_REL
    if preserve_ref_count and tp_path.is_file():
        seen_meta: set[str] = set()
        for raw in tp_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if _TITLE_PAGE_META_LINE_RE.match(raw):
                cleaned = _norm_ws(raw)
                key_prefix = cleaned.split(":", 1)[0].strip().casefold()
                if key_prefix not in seen_meta:
                    preserved_meta.append(cleaned)
                    seen_meta.add(key_prefix)
    blocks = [f"# {title}", *lines, *extra_lines, *preserved_meta]
    return "\n\n".join(blocks) + "\n"


def sync_title_page_markdown(project: Path, *, force: bool = False) -> Path | None:
    """Write 08_submission/integration/title_page.md when policy requires one (or --force)."""
    _, needs_sep, problems = title_page_policy(project)
    if problems and not force:
        raise ValueError("; ".join(problems))
    tp_path = project / TITLE_PAGE_MD_REL
    if not needs_sep and not force:
        if tp_path.is_file():
            tp_path.unlink()
        return None
    content = render_title_page_markdown(project, preserve_ref_count=True)
    tp_path.parent.mkdir(parents=True, exist_ok=True)
    tp_path.write_text(content, encoding="utf-8")
    return tp_path


def inject_docx_author_block(doc, project: Path, *, manuscript_inputs: list[Path] | None = None) -> None:
    """Insert the single-source author block on page 1 of a non-blinded manuscript DOCX."""
    if is_blinded(project) or not structured_author_ready(project):
        return
    lines = render_author_lines(project)
    existing_texts = [_norm_ws(p.text) for p in doc.paragraphs if p.text.strip()]
    if all(_norm_ws(line) in existing_texts for line in lines):
        return

    # Find the Abstract heading paragraph; insert right before it (i.e. right under Title on page 1).
    insert_before = None
    title_seen = False
    for p in doc.paragraphs:
        txt = p.text.strip()
        if not txt:
            continue
        if not title_seen:
            title_seen = True
            continue
        if txt.casefold() == "abstract":
            insert_before = p
            break
    if insert_before is None:
        return
    for line in lines:
        insert_before.insert_paragraph_before(line)


def _docx_front_paragraphs(path: Path) -> tuple[str, list[str]]:
    """Extract (title, paragraphs_before_abstract_or_end) from a DOCX file."""
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    paras: list[str] = []
    for p in root.findall(".//w:p", NS):
        txt = "".join(t.text or "" for t in p.findall(".//w:t", NS)).strip()
        if txt:
            paras.append(_norm_ws(txt.replace("\u00a0", " ")))
    if not paras:
        return "", []
    title = paras[0]
    rest: list[str] = []
    for txt in paras[1:]:
        if txt.casefold() == "abstract":
            break
        if _TITLE_PAGE_META_LINE_RE.match(txt):
            continue
        rest.append(txt)
    return title, rest


def verify_author_placement(project: Path, stage_id: str) -> list[str]:
    """Enforce v1.28+ author-placement and single-source consistency across S20-S25."""
    problems: list[str] = []
    ms_has_authors, needs_sep, pol_problems = title_page_policy(project)
    problems.extend(pol_problems)

    if stage_id == "S20_journal":
        return problems

    author_path = project / AUTHOR_REL
    if not author_path.is_file():
        return problems + [f"{AUTHOR_REL} missing"]
    try:
        facts = json.loads(author_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return problems + [f"{AUTHOR_REL}: invalid JSON ({exc})"]

    problems.extend(validate_author_info(facts, strict=True))
    if problems:
        return problems

    expected_title = _norm_typography(resolve_manuscript_title(project))
    expected_lines = [_norm_typography(line) for line in render_author_lines(project)]
    expected_tp_lines = _flatten_blocks_for_docx([*render_author_lines(project), *render_title_page_extra_lines(project)])

    tp_md = project / TITLE_PAGE_MD_REL
    if needs_sep:
        if not tp_md.is_file():
            problems.append(
                f"{TITLE_PAGE_MD_REL} missing (required because journal is double-blind or explicitly mandates a separate title page); "
                "run tools/manuscript/author_block.py sync"
            )
        else:
            rendered = render_title_page_markdown(project, preserve_ref_count=True)
            if _norm_ws(tp_md.read_text(encoding="utf-8", errors="replace")) != _norm_ws(rendered):
                problems.append(
                    f"{TITLE_PAGE_MD_REL} diverges from single-source {AUTHOR_REL}; "
                    "regenerate with tools/manuscript/author_block.py sync"
                )
    else:
        if tp_md.is_file():
            problems.append(
                f"{TITLE_PAGE_MD_REL} should not exist for a non-blinded journal that does not explicitly require a separate title page; "
                "run tools/manuscript/author_block.py sync to clean up"
            )

    if stage_id not in {"S23_package", "S24_package_human_review", "S25_submission_audit"}:
        return problems

    manifest_path = project / MANIFEST_REL
    if not manifest_path.is_file():
        return problems + [f"{MANIFEST_REL} missing"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return problems + [f"{MANIFEST_REL}: invalid JSON ({exc})"]

    uploads_by_role: dict[str, list[Path]] = {}
    for item in manifest.get("items", []):
        if item.get("upload", True) is False:
            continue
        role = str(item.get("role", "")).strip().casefold()
        raw = str(item.get("file", "")).strip()
        if raw:
            try:
                _, resolved = _safe_path(project, raw)
                uploads_by_role.setdefault(role, []).append(resolved)
            except ValueError as exc:
                problems.append(str(exc))

    ms_files = [p for p in uploads_by_role.get("manuscript", []) if p.is_file() and p.suffix.lower() == ".docx"]
    tp_files = [p for p in uploads_by_role.get("title_page", []) if p.is_file() and p.suffix.lower() == ".docx"]

    if not ms_files:
        problems.append("manifest lacks a built manuscript DOCX")
    else:
        ms_title, ms_front = _docx_front_paragraphs(ms_files[0])
        if ms_has_authors:
            if _norm_typography(ms_title) != expected_title:
                problems.append("manuscript.docx first-page title differs from selected title")
            if [_norm_typography(x) for x in ms_front] != expected_lines:
                problems.append(
                    "non-blinded manuscript.docx page 1 lacks the exact single-source author block "
                    "(title, authors, affiliations, corresponding author + contact, ORCID); rebuild with build_docx.py"
                )
        else:
            if ms_front:
                problems.append("double-blind manuscript.docx must remain anonymous before Abstract (found front-matter lines)")
            from .journalspec import blind_problems
            problems.extend(blind_problems(ms_files[0], project, "manuscript"))

    if needs_sep:
        if not tp_files:
            problems.append("separate title_page.docx upload is required by blinding/guideline rule but missing from manifest")
        else:
            tp_title, tp_front = _docx_front_paragraphs(tp_files[0])
            if _norm_typography(tp_title) != expected_title or [_norm_typography(x) for x in tp_front] != expected_tp_lines:
                problems.append(
                    "title_page.docx diverges from single-source 00_input/author_info.json; "
                    "run author_block.py sync and rebuild title_page.docx"
                )
    else:
        if "title_page" in uploads_by_role:
            problems.append(
                "non-blinded journal without an explicit separate-title-page guideline rule must NOT upload a separate title_page.docx"
            )
    return problems
