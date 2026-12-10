"""Selected-journal presentation settings. No unsourced numeric caps or global CSL edits."""
from __future__ import annotations
import json
import re
from pathlib import Path

SPELLINGS = {"colour": "color", "colours": "colors", "centre": "center", "centres": "centers",
             "analyse": "analyze", "analysed": "analyzed", "analyses": "analyses", "analysing": "analyzing",
             "randomised": "randomized", "randomisation": "randomization", "tumour": "tumor",
             "haemoglobin": "hemoglobin", "modelling": "modeling", "modelled": "modeled"}


def load(project: Path) -> dict:
    path = project / "08_submission/target_journal.json"
    if not path.is_file(): return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict): raise ValueError("target_journal.json must be an object")
    return value


def aliases(target: dict) -> dict:
    value = target.get("main_text_headings", {})
    allowed_keys = {
        "Abstract", "Introduction", "Aim", "Methods", "Ethics approval",
        "Results", "Discussion", "Conclusion", "Declarations and Statements",
        "References", "Figure legends",
    }
    if not isinstance(value, dict) or any(key not in allowed_keys
                                         or not isinstance(label, str) or not label.strip() for key, label in value.items()):
        raise ValueError("main_text_headings must map canonical body sections to actual journal labels")
    if len({label.casefold() for label in value.values()}) != len(value):
        raise ValueError("journal heading labels must be unique")
    return value


def required_main_sections(project: Path) -> list[str]:
    """Return optional journal-mandated top-level section heading list from requirements/target."""
    for rel in ("08_submission/submission_requirements.json", "08_submission/target_journal.json"):
        path = project / rel
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        raw = data.get("required_main_sections")
        if raw is None:
            continue
        if not isinstance(raw, list) or not raw or any(not isinstance(x, str) or not x.strip() for x in raw):
            raise ValueError(f"{rel}: required_main_sections must be a non-empty list of section heading strings")
        return [x.strip() for x in raw]
    return []


def _heading_near_variants(heading: str) -> set[str]:
    low = heading.strip().casefold()
    variants = {low}
    if low.endswith("s") and len(low) > 2:
        variants.add(low[:-1])
    else:
        variants.add(low + "s")
    groups = [
        {"method", "methods", "materials and methods", "patients and methods"},
        {"conclusion", "conclusions"},
        {"aim", "aims", "objective", "objectives"},
        {"ethics approval", "ethics", "ethical approval", "ethics statement"},
        {"declarations", "declarations and statements", "statements and declarations", "statements"},
    ]
    for grp in groups:
        if low in grp:
            variants.update(grp)
    variants.discard(low)
    return variants


def check_required_sections(
    h1_headings: list[str],
    h2_headings: list[str],
    required: list[str],
    *,
    label: str = "manuscript",
) -> list[str]:
    """Verify journal-mandated H1 section names, singular/plural exactness, non-demotion, and order."""
    if not required:
        return []
    h1_norm = [re.sub(r"^\d+(?:\.\d+)*[. ]*", "", h).strip().rstrip(":").casefold() for h in h1_headings]
    h2_norm = [re.sub(r"^\d+(?:\.\d+)*[. ]*", "", h).strip().rstrip(":").casefold() for h in h2_headings]
    problems: list[str] = []
    matched_positions: list[int] = []
    for req in required:
        req_low = req.strip().casefold()
        if req_low in h1_norm:
            matched_positions.append(h1_norm.index(req_low))
            continue
        near = _heading_near_variants(req)
        alt_h1 = next((h1_headings[i] for i, val in enumerate(h1_norm) if val in near), None)
        if alt_h1:
            problems.append(
                f"{label}: required top-level section '{req}' missing (found H1 '{alt_h1}' instead; "
                "match the exact singular/plural heading required by the journal)"
            )
            continue
        demoted = next((h2_headings[i] for i, val in enumerate(h2_norm) if val == req_low or val in near), None)
        if demoted:
            problems.append(
                f"{label}: required top-level section '{req}' was demoted to a subheading ('{demoted}') instead of a top-level H1 heading"
            )
            continue
        problems.append(f"{label}: required top-level section '{req}' missing")
    if len(matched_positions) == len(required) and matched_positions != sorted(matched_positions):
        problems.append(
            f"{label}: required top-level section order mismatch; expected {', '.join(required)}"
        )
    return problems


def spelling(text: str, system: str) -> str:
    if not system: return text
    system = system.casefold().strip()
    if system.startswith(("american", "us ")) or system in {"us", "en-us"}: system = "american"
    elif system.startswith(("british", "uk ")) or system in {"uk", "en-gb"}: system = "british"
    if system not in {"american", "british"}: raise ValueError("spelling must be american or british")
    mapping = SPELLINGS if system == "american" else {v: k for k, v in SPELLINGS.items() if k != v}
    def replace(match):
        word = match.group(); replacement = mapping.get(word.casefold(), word)
        return replacement.upper() if word.isupper() else replacement.capitalize() if word.istitle() else replacement
    return re.sub(r"\b(?:" + "|".join(re.escape(word) for word in mapping) + r")\b", replace, text, flags=re.I)


def number_text(text: str, config: dict) -> str:
    # No rounding. Separators/leading-zero only, never IDs, DOI, version strings or dates.
    if not config: return text
    separator = config.get("thousands")
    if separator == "thin": separator = "\u2009"
    if separator not in {None, "", ",", " ", "\u2009", "\u202f"}: raise ValueError("unsupported thousands separator")
    if config.get("decimal", ".") != ".": raise ValueError("medical decimal point must remain '.'; resolve an explicit journal exception first")
    pattern = r"(?<![\w./\-])([+\-−]?)(\d{1,3}(?:,\d{3})+|\d{4,})(\.\d+)?(?![\w./\-])"
    def format_number(match):
        if separator is None: return match[0]
        digits = match[2].replace(",", "")
        if not match[3] and 1900 <= int(digits) <= 2100 and not re.search(r"[nN]\s*=\s*$", text[:match.start()]): return match[0]
        grouped = separator.join([digits[:len(digits)%3]] + [digits[i:i+3] for i in range(len(digits)%3, len(digits), 3)]).lstrip(separator) if separator else digits
        return match[1] + grouped + (match[3] or "")
    text = re.sub(pattern, format_number, text)
    if config.get("leading_zero", True): text = re.sub(r"(?<![\w.])([+\-−]?)\.(\d+)", r"\g<1>0.\2", text)
    if config.get("p_space") is not None:
        text = re.sub(r"([<≤>≥])\s*(?=\d)", lambda match: match[1] + (" " if config["p_space"] else ""), text)
    if config.get("minus") == "unicode": text = re.sub(r"(?<!\w)-(?=\d)", "−", text)
    elif config.get("minus") == "hyphen": text = text.replace("−", "-")
    elif config.get("minus") is not None: raise ValueError("minus must be unicode or hyphen")
    if config.get("interval") is not None:
        interval = config["interval"]
        if interval not in {" to ", "–", " – "}: raise ValueError("interval must be ' to ' or an en-dash")
        text = re.sub(r"(?<=\d)\s*(?:to|–)\s*(?=[+\-−]?\d)", interval, text)
    return text


def label_text(text: str, project: Path, *, format_numbers=True) -> str:
    target = load(project)
    from .state import State
    state = State(project)
    system = target.get("spelling") or state.config().get("targets", {}).get("spelling", "")
    from .clinicalpresentation import label,profile
    journal=(project/"08_submission/integration/artifact_plan.json").is_file() and state.exists() and state.load().current.startswith(("S20_","S21_","S22_","S23_","S24_","S25_"))
    text=label(text,project,journal=journal)
    text=spelling(text,system)
    return number_text(text,target.get("number_format") or profile(project,journal).get("number_format", {})) if format_numbers else text


_ADMIN_INFO_KEY_RE = re.compile(
    r"ethic|irb|approval|grant|funding|support|registration|phone|tel|fax|orcid|postal|zip|address|contact|institution|affiliation|department",
    re.I,
)
_ADMIN_SUBTOKEN_KEY_RE = re.compile(
    r"ethic|irb|approval|grant|funding|support|registration|phone|tel|fax|orcid|postal|zip",
    re.I,
)
_ADMIN_SAFE_SUBTOKEN_RE = re.compile(
    r"(?:\+\d[\d\s\-().]{5,}\d|\b\d{4}-\d{4}-\d{4}-\d{3}[\dX]\b|\b[A-Za-z]{2,}[-/]?\d[\w\-/]{2,}\b|\b\d{5,}\b)"
)
_ADMIN_PURE_FILES = frozenset({
    "title_page.md",
    "statements.md",
    "declarations.md",
    "declaration_of_interests.md",
    "coi_forms.md",
})
_ADMIN_SECTION_HEADING_RE = re.compile(
    r"(?ms)^#{1,3}\s+(?:"
    r"Declarations?(?:\s+and\s+Statements?|\s+of\s+Interest)?|"
    r"Statements?(?:\s+and\s+Declarations?)?|"
    r"Ethics?(?:\s+approval|\s+statement|\s+declarations?)?|"
    r"Ethical\s+(?:approval|considerations|statement)|"
    r"Funding(?:\s+statement|\s+sources?)?|"
    r"Financial\s+(?:support|disclosure)|"
    r"Competing\s+interests?|"
    r"Conflicts?\s+of\s+interest|"
    r"Disclosures?|"
    r"Author\s+contributions?|"
    r"Acknowledg(?:e)?ments?|"
    r"Data\s+(?:availability|sharing)(?:\s+statement)?|"
    r"(?:Trial\s+|Clinical\s+trial\s+|Study\s+)?Registration"
    r")\s*#*\s*\n.*?(?=^#{1,3}\s+\S|\Z)",
    re.I,
)
_FRONT_AUTHOR_BLOCK_RE = re.compile(
    r"\A(\s*#\s+[^\n]+\n)(.*?)(?=^\s*#{1,2}\s+(?:Abstract|Summary|Introduction|Background|Methods?|Patients\s+and\s+Methods|Materials\s+and\s+Methods|Main\s+Text)\b)",
    re.I | re.M | re.S,
)


def _blank_keep_newlines(value: str) -> str:
    return re.sub(r"[^\n]", " ", value)


def admin_scrub(text: str, project: Path, rel: str) -> str:
    path = project / "00_input/author_info.json"
    from .authorblock import _TITLE_PAGE_META_LINE_RE, render_author_lines, render_title_page_extra_lines

    identifiers: set[str] = set()
    if path.is_file():
        def collect(value, key=""):
            if isinstance(value, dict):
                for name, item in value.items():
                    collect(item, key + "." + str(name))
            elif isinstance(value, list):
                for item in value:
                    collect(item, key)
            elif isinstance(value, str) and re.search(r"\d", value):
                stripped = value.strip()
                if _ADMIN_INFO_KEY_RE.search(key) and len(stripped) >= 3:
                    identifiers.add(stripped)
                if _ADMIN_SUBTOKEN_KEY_RE.search(key):
                    for sub in _ADMIN_SAFE_SUBTOKEN_RE.findall(stripped):
                        if len(sub.strip()) >= 5:
                            identifiers.add(sub.strip())
        try:
            collect(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            pass
        for renderer in (render_author_lines, render_title_page_extra_lines):
            try:
                for block in renderer(project):
                    for subline in str(block).splitlines():
                        cleaned_sub = re.sub(r"^#{1,6}\s+", "", subline.strip()).strip()
                        if cleaned_sub and re.search(r"\d", cleaned_sub):
                            identifiers.add(cleaned_sub)
            except Exception:
                pass

    ordered = sorted(identifiers, key=len, reverse=True)

    def clean(block: str, *, strip_meta_lines: bool = False) -> str:
        if strip_meta_lines:
            block = "\n".join(
                _blank_keep_newlines(ln) if _TITLE_PAGE_META_LINE_RE.match(ln) else ln
                for ln in block.split("\n")
            )
        for identifier in ordered:
            if identifier in block:
                block = block.replace(identifier, _blank_keep_newlines(identifier))
        return block

    fname = Path(rel).name.casefold()
    if fname in _ADMIN_PURE_FILES:
        return clean(text, strip_meta_lines=(fname == "title_page.md"))
    if fname == "cover_letter.md":
        return clean(text, strip_meta_lines=False)

    def _clean_front(match: re.Match[str]) -> str:
        title_line, front = match.group(1), match.group(2)
        if re.search(r"(?m)^\s*#{1,3}\s+\S", front):
            return match.group(0)
        return title_line + clean(front, strip_meta_lines=True)

    scrubbed = _FRONT_AUTHOR_BLOCK_RE.sub(_clean_front, text, count=1)
    return _ADMIN_SECTION_HEADING_RE.sub(lambda match: clean(match.group(0)), scrubbed)


def identities(project: Path) -> list[str]:
    path = project / "00_input/author_info.json"
    if not path.is_file(): return []
    value = json.loads(path.read_text(encoding="utf-8")); result = []
    for author in value.get("authors", []):
        if isinstance(author, str): result.append(author)
        elif isinstance(author, dict):
            result += [str(author[key]) for key in ("name", "full_name", "email") if author.get(key)]
    corresponding = value.get("corresponding", {})
    if isinstance(corresponding, dict): result += [str(corresponding[key]) for key in ("name", "email") if corresponding.get(key)]
    return sorted({name.strip() for name in result if len(name.strip()) >= 4})


def blind_problems(path: Path, project: Path, role: str) -> list[str]:
    if not load(project).get("blinded_main_manuscript") or role in {"title_page", "cover_letter", "coi_forms", "statements"}: return []
    import zipfile
    from xml.etree import ElementTree as ET
    with zipfile.ZipFile(path) as archive:
        text = "\n".join(" ".join(ET.fromstring(archive.read(name)).itertext()) for name in archive.namelist()
                         if name.endswith(".xml") and (name.startswith("docProps/") or re.fullmatch(r"word/(document|header\d+|footer\d+|comments|footnotes|endnotes)\.xml", name)))
    return [f"{path.name}: review-facing author identity remains ({identity})" for identity in identities(project) if identity.casefold() in text.casefold()]


def apply_docx(doc, target: dict, role: str) -> None:
    if role=="manuscript" and "line_numbers" in target:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        if type(target["line_numbers"]) is not bool: raise ValueError("line_numbers must be the journal's explicit boolean requirement")
        for section in doc.sections:
            for node in list(section._sectPr.findall(qn("w:lnNumType"))): section._sectPr.remove(node)
            if target["line_numbers"]:
                node=OxmlElement("w:lnNumType"); node.set(qn("w:countBy"),"1"); node.set(qn("w:restart"),"continuous")
                section._sectPr.insert_element_before(node,"w:pgNumType","w:cols","w:formProt","w:vAlign","w:noEndnote","w:titlePg","w:textDirection","w:bidi","w:rtlGutter","w:docGrid","w:printerSettings","w:sectPrChange")
    heads = aliases(target); keywords = target.get("keywords", {})
    separator = keywords.get("separator", ", ")
    if separator not in {",", ", ", ";", "; "}: raise ValueError("keyword separator must be a sourced comma or semicolon")
    if target.get("blinded_main_manuscript") and role not in {"title_page", "cover_letter", "coi_forms", "statements"}:
        doc.core_properties.author = ""; doc.core_properties.last_modified_by = ""
    for paragraph in doc.paragraphs:
        name = paragraph.style.name if paragraph.style else ""
        if re.match(r"Heading [1-9]$", name) and paragraph.text in heads: paragraph.text = heads[paragraph.text]
        if paragraph.text.strip().casefold().startswith("keywords:"):
            terms = [term.strip() for term in re.split(r"[,;]", paragraph.text.split(":", 1)[1]) if term.strip()]
            for key, passes in (("min", lambda count, limit: count >= limit), ("max", lambda count, limit: count <= limit)):
                limit = keywords.get(key)
                if limit is not None and (type(limit) is not int or not passes(len(terms), limit)):
                    raise ValueError(f"actual keywords violate journal keywords.{key}")
            paragraph.text = "Keywords: " + separator.join(terms)
        if role not in {"title_page", "cover_letter", "statements", "coi_forms"} and name != "Bibliography":
            if role == "manuscript" and paragraph.text.strip().startswith(("Authors: ", "Affiliations: ", "Corresponding author: ", "ORCID: ")):
                continue
            from docx.oxml.ns import qn
            w_t = qn("w:t")
            xml_space = "{http://www.w3.org/XML/1998/namespace}space"
            for run in paragraph.runs:
                # Mutate <w:t> text nodes in place so non-text run children (<w:drawing>, <w:pict>,
                # <w:tab>, <w:br>, <w:fldChar>) are never destroyed by python-docx's Run.text setter.
                for t_node in run._r.findall(w_t):
                    if t_node.text:
                        updated = number_text(
                            spelling(t_node.text, target.get("spelling", "")),
                            target.get("number_format", {}),
                        )
                        if updated != t_node.text:
                            t_node.text = updated
                            if updated[:1].isspace() or updated[-1:].isspace():
                                t_node.set(xml_space, "preserve")


LOCAL_PATH = re.compile(r"(?i)(?:\b[A-Z]:[\\/]|file://|\\\\[^\\\s]+\\|/(?:Users|home|workspace)/)")


def metadata_problems(path: Path) -> list[str]:
    import zipfile
    from xml.etree import ElementTree as ET
    problems = []
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if name.startswith("docProps/") and name.endswith(".xml"):
                root = ET.fromstring(archive.read(name))
                if any(LOCAL_PATH.search(value) for node in root.iter()
                       for value in [node.text or "", *node.attrib.values()]):
                    problems.append(f"{path.name}: local filesystem path in {name}")
    return problems


def docx_problems(path: Path, target: dict, project: Path, role: str) -> list[str]:
    from docx import Document
    doc = Document(path); problems = []
    if role == "manuscript":
        if "line_numbers" in target:
            from docx.oxml.ns import qn
            for section in doc.sections:
                nodes=section._sectPr.findall(qn("w:lnNumType"))
                expected=target["line_numbers"]
                if type(expected) is not bool or (expected and (len(nodes)!=1 or nodes[0].get(qn("w:countBy"))!="1" or nodes[0].get(qn("w:restart"))!="continuous")) or (expected is False and nodes):
                    problems.append("actual Word line numbering differs from explicit journal requirement")
        actual = {paragraph.text.strip() for paragraph in doc.paragraphs}
        for canonical, label in aliases(target).items():
            if canonical not in {"Introduction","Aim","Methods","Ethics approval","Results","Discussion","Conclusion"}: continue
            if label not in actual: problems.append(f"journal body heading missing: {label}")
        req_secs = required_main_sections(project)
        if req_secs:
            from .submission import docx_top_level_headings
            h1, h2 = docx_top_level_headings(path)
            problems.extend(check_required_sections(h1, h2, req_secs, label=path.name))
        for paragraph in doc.paragraphs:
            if paragraph.text.strip().casefold().startswith("keywords:"):
                value = paragraph.text.split(":", 1)[1].strip(); config = target.get("keywords", {})
                terms = [part.strip() for part in re.split(r"[,;]", value) if part.strip()]
                if any((key == "min" and len(terms) < limit) or (key == "max" and len(terms) > limit)
                       for key, limit in config.items() if key in {"min", "max"} and limit is not None):
                    problems.append("actual Word keyword count violates selected journal")
                separator = config.get("separator", ", ").strip()
                if (separator == ";" and "," in value) or (separator == "," and ";" in value): problems.append("actual Word keyword separator differs from journal")
    problems += blind_problems(path, project, role)
    problems += metadata_problems(path)
    return problems
