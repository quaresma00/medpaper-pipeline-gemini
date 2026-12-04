"""Shared figure-legend parsing, main-vs-supplementary separation, and DOCX page-break checks."""
from __future__ import annotations

import re
from xml.etree import ElementTree as ET

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W}

# Heading or paragraph-start figure legend label (never matches mid-sentence "(see Figure S1)")
LEGEND_ENTRY_HEADING_RE = re.compile(
    r"(?mi)^\s{0,3}(?:#{2,6}\s+|\*\*\s*)?"
    r"((?:supplementary\s+|supplemental\s+|suppl\.?\s+)?(?:e[- ]?fig(?:ure)?\.?\s*\d+|fig(?:ure)?\.?\s*s?\d+))"
    r"\b[.:)]?\**\s*(.*)$"
)

SUPP_FIG_ID_RE = re.compile(
    r"(?i)^(?:(?:supplementary|supplemental|suppl\.?)\s+fig(?:ure)?\.?\s*s?\d+"
    r"|e[- ]?fig(?:ure)?\.?\s*\d+"
    r"|fig(?:ure)?\.?\s*s\d+)\b"
)


def is_supplementary_figure_id(label: str) -> bool:
    """Return True if *label* names a supplementary figure (e.g. Figure S1, Supplementary Figure 1, eFigure 1)."""
    return bool(SUPP_FIG_ID_RE.match(label.strip().rstrip(".:)")))


def canon_figure_id(label: str) -> str:
    """Canonicalize figure identifiers so 'Supplementary Figure 1', 'Fig. S1', and 'Figure S1' map identically."""
    cleaned = re.sub(r"\s+", " ", label.strip().rstrip(".:)")).casefold()
    m_supp = re.match(
        r"^(?:(?:supplementary|supplemental|suppl\.?)\s+fig(?:ure)?\.?\s*s?(\d+)"
        r"|e[- ]?fig(?:ure)?\.?\s*(\d+)"
        r"|fig(?:ure)?\.?\s*s(\d+))$",
        cleaned,
    )
    if m_supp:
        num = next(g for g in m_supp.groups() if g is not None)
        return f"figure s{int(num)}"
    m_main = re.match(r"^fig(?:ure)?\.?\s*(\d+)$", cleaned)
    if m_main:
        return f"figure {int(m_main.group(1))}"
    return cleaned


def parse_legend_blocks(text: str) -> list[dict]:
    """Parse a figure-legends Markdown document or section into ordered entry dicts."""
    # Strip top-level '# Figure legends' / '# Supplementary figure legends' if present
    body = re.sub(r"(?mi)^\s{0,3}#\s+[^\n]*figure\s+legends?[^\n]*\n?", "", text.strip(), count=1)
    # Prefer explicit markdown subheadings (## Figure 1) when present; otherwise allow paragraph-lead labels
    md_headings = list(
        re.finditer(
            r"(?mi)^\s{0,3}(#{2,6})\s+"
            r"((?:supplementary\s+|supplemental\s+|suppl\.?\s+)?(?:e[- ]?fig(?:ure)?\.?\s*\d+|fig(?:ure)?\.?\s*s?\d+))"
            r"\b[.:)]?\s*(.*)$",
            body,
        )
    )
    entries: list[dict] = []
    if md_headings:
        for idx, match in enumerate(md_headings):
            start = match.start()
            end = md_headings[idx + 1].start() if idx + 1 < len(md_headings) else len(body)
            raw_block = body[start:end].strip()
            raw_id = re.sub(r"\s+", " ", match.group(2).strip())
            inline_tail = match.group(3).strip()
            after_heading = body[match.end():end].strip()
            combined_body = "\n".join(p for p in (inline_tail, after_heading) if p).strip()
            entries.append({
                "raw_id": raw_id,
                "canon_id": canon_figure_id(raw_id),
                "is_supp": is_supplementary_figure_id(raw_id),
                "block_markdown": raw_block,
                "body_text": combined_body,
            })
        return entries

    para_matches = list(LEGEND_ENTRY_HEADING_RE.finditer(body))
    for idx, match in enumerate(para_matches):
        start = match.start()
        end = para_matches[idx + 1].start() if idx + 1 < len(para_matches) else len(body)
        raw_block = body[start:end].strip()
        raw_id = re.sub(r"\s+", " ", match.group(1).strip())
        inline_tail = match.group(2).strip()
        after_first = body[match.end():end].strip()
        combined_body = "\n".join(p for p in (inline_tail, after_first) if p).strip()
        entries.append({
            "raw_id": raw_id,
            "canon_id": canon_figure_id(raw_id),
            "is_supp": is_supplementary_figure_id(raw_id),
            "block_markdown": raw_block,
            "body_text": combined_body,
        })
    return entries


def filter_figure_legends_markdown(text: str, *, scope: str = "main", heading: str = "Figure legends") -> str:
    """Return a clean Markdown section containing only main ('main') or supplementary ('supp') figure legends."""
    if scope not in {"main", "supp", "all"}:
        raise ValueError(f"invalid legend scope: {scope!r}")
    entries = parse_legend_blocks(text)
    if scope == "main":
        kept = [e["block_markdown"] for e in entries if not e["is_supp"]]
    elif scope == "supp":
        kept = [e["block_markdown"] for e in entries if e["is_supp"]]
    else:
        kept = [e["block_markdown"] for e in entries]
    if not kept:
        return f"# {heading}".strip()
    return f"# {heading}\n\n" + "\n\n".join(kept)


def find_supplementary_legend_leaks(section_text: str) -> list[str]:
    """Detect any supplementary figure legend entries placed inside a main-manuscript Figure legends section."""
    leaks: list[str] = []
    for entry in parse_legend_blocks(section_text):
        if entry["is_supp"]:
            leaks.append(entry["raw_id"])
    # Also catch paragraph-lead supplementary labels inside a document that used ## for main figures!
    for line in section_text.splitlines():
        m = LEGEND_ENTRY_HEADING_RE.match(line.strip())
        if m and is_supplementary_figure_id(m.group(1)):
            raw = re.sub(r"\s+", " ", m.group(1).strip())
            if all(canon_figure_id(raw) != canon_figure_id(existing) for existing in leaks):
                leaks.append(raw)
    return leaks


def figure_legends_heading_aliases(project=None) -> set[str]:
    names = {"figure legends", "figure legend", "legends", "legends to figures"}
    if project is not None:
        try:
            from .journalspec import aliases, load as load_target
            mapped = aliases(load_target(project))
            for k, v in mapped.items():
                if k.strip().casefold() == "figure legends" and str(v).strip():
                    names.add(str(v).strip().casefold())
        except Exception:
            pass
    return names


def references_heading_aliases(project=None) -> set[str]:
    names = {"references", "reference", "bibliography", "literature cited"}
    if project is not None:
        try:
            from .journalspec import aliases, load as load_target
            mapped = aliases(load_target(project))
            for k, v in mapped.items():
                if k.strip().casefold() == "references" and str(v).strip():
                    names.add(str(v).strip().casefold())
        except Exception:
            pass
    return names


def docx_figure_legends_starts_on_new_page(root: ET.Element, project=None) -> bool:
    """Return True if no References+Figure legends pair exists, or if a page/section break separates them."""
    body = root.find("w:body", NS)
    if body is None:
        return True
    ref_names = references_heading_aliases(project)
    leg_names = figure_legends_heading_aliases(project)
    children = list(body)
    ref_idx: int | None = None
    leg_idx: int | None = None
    for idx, child in enumerate(children):
        if child.tag != f"{{{W}}}p":
            continue
        txt = "".join(t.text or "" for t in child.findall(".//w:t", NS)).strip()
        if not txt:
            continue
        pstyle = child.find("w:pPr/w:pStyle", NS)
        sid = pstyle.get(f"{{{W}}}val", "") if pstyle is not None else ""
        is_heading = sid in {"SectionHeading", "Heading1", "Heading 1"} or any(
            b.get(f"{{{W}}}name", "").startswith("medpaper_section_")
            for b in child.findall(".//w:bookmarkStart", NS)
        )
        if is_heading and txt.casefold() in ref_names and ref_idx is None:
            ref_idx = idx
        elif is_heading and txt.casefold() in leg_names and ref_idx is not None and leg_idx is None:
            leg_idx = idx
            break
    if ref_idx is None or leg_idx is None:
        return True

    # Locate the last visible content block (non-empty <w:p> or <w:tbl>) immediately preceding Figure legends
    prev_idx = ref_idx
    for k in range(leg_idx - 1, ref_idx - 1, -1):
        elem = children[k]
        if elem.tag == f"{{{W}}}tbl":
            prev_idx = k
            break
        if elem.tag == f"{{{W}}}p" and "".join(t.text or "" for t in elem.findall(".//w:t", NS)).strip():
            prev_idx = k
            break

    # 1) Check any paragraph between prev_idx and leg_idx - 1 for a page break or section break
    for k in range(prev_idx, leg_idx):
        elem = children[k]
        if elem.tag != f"{{{W}}}p":
            continue
        ppr = elem.find("w:pPr", NS)
        if ppr is not None and ppr.find("w:sectPr", NS) is not None:
            return True
        for br in elem.findall(".//w:br", NS):
            if br.get(f"{{{W}}}type") == "page":
                return True

    # 2) Check the Figure legends heading paragraph itself BEFORE its first visible <w:t> text
    leg_p = children[leg_idx]
    for node in leg_p.iter():
        if node.tag == f"{{{W}}}br" and node.get(f"{{{W}}}type") == "page":
            return True
        if node.tag == f"{{{W}}}t" and (node.text or "").strip():
            break
    return False
