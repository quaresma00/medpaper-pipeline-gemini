"""Native medical Word tables from declared XLSX sheets, without pipe-table conversion."""
from __future__ import annotations

import json
from pathlib import Path

from docx.enum.section import WD_SECTION_START, WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Twips

from .packagefreeze import _safe_path


def load_spec(project: Path, path: Path) -> tuple[list[dict], list[Path]]:
    value = json.loads(path.read_text(encoding="utf-8"))
    entries = value.get("tables")
    if not isinstance(entries, list) or not entries:
        raise ValueError("table specification requires a nonempty tables list")
    files = [path]
    ids = set()
    for entry in entries:
        if not entry.get("id") or entry["id"] in ids:
            raise ValueError("table IDs must be explicit and unique")
        ids.add(entry["id"])
        source = _safe_path(project, entry.get("file", ""))[1]
        if source.suffix.lower() != ".xlsx" or not source.is_file():
            raise ValueError("table source must be an existing project XLSX")
        if not entry.get("sheet"):
            raise ValueError("declare the exact worksheet; never silently use the first sheet")
        if entry.get("orientation", "auto") not in {"auto", "portrait", "landscape"}:
            raise ValueError("table orientation must be auto, portrait or landscape")
        files.append(source)
    return entries, files


def _border(cell, top: int = 0, bottom: int = 0) -> None:
    properties = cell._tc.get_or_add_tcPr()
    old = properties.find(qn("w:tcBorders"))
    if old is not None:
        properties.remove(old)
    borders = OxmlElement("w:tcBorders")
    for edge in ("top", "bottom", "left", "right", "insideH", "insideV"):
        node = OxmlElement(f"w:{edge}")
        size = top if edge == "top" else bottom if edge == "bottom" else 0
        node.set(qn("w:val"), "single" if size else "nil")
        if size:
            node.set(qn("w:sz"), str(size))
            node.set(qn("w:color"), "000000")
        borders.append(node)
    properties.append(borders)


def _geometry(section, orientation: str, style: dict) -> None:
    width, height = (8.5, 11) if str(style["paper_size"]).upper() == "LETTER" else (8.2677, 11.6929)
    landscape = orientation == "landscape"
    section.orientation = WD_ORIENT.LANDSCAPE if landscape else WD_ORIENT.PORTRAIT
    section.page_width = Inches(height if landscape else width)
    section.page_height = Inches(width if landscape else height)
    margin = Inches(float(style["margins_in"]))
    section.top_margin = section.bottom_margin = section.left_margin = section.right_margin = margin
    # Never restart numbering when crossing a table section.
    numbering = section._sectPr.find(qn("w:pgNumType"))
    if numbering is not None:
        numbering.attrib.pop(qn("w:start"), None)


def _strip_leading_page_break(p_elem) -> None:
    """Remove a leading explicit <w:br w:type='page'/> before visible text when a section break already starts a new page."""
    for run in list(p_elem.findall(qn("w:r"))):
        has_visible = any((t.text or "").strip() for t in run.findall(qn("w:t")))
        for br in list(run.findall(qn("w:br"))):
            if br.get(qn("w:type")) == "page" and not has_visible:
                run.remove(br)
        if has_visible:
            for node in list(run):
                if node.tag == qn("w:br") and node.get(qn("w:type")) == "page":
                    run.remove(node)
                elif node.tag == qn("w:t") and (node.text or "").strip():
                    break
            break
        if len(run) == 0 or (len(run) == 1 and run[0].tag == qn("w:rPr")):
            p_elem.remove(run)


def _detach_trailing_figure_legends(doc, project: Path) -> list:
    """Detach '# Figure legends' and its body paragraphs after References so tables precede Figure legends."""
    from .figurelegends import figure_legends_heading_aliases, references_heading_aliases

    ref_names = references_heading_aliases(project)
    leg_names = figure_legends_heading_aliases(project)
    body = doc.element.body
    children = list(body)
    ref_idx: int | None = None
    leg_idx: int | None = None
    for idx, child in enumerate(children):
        if child.tag != qn("w:p"):
            continue
        txt = "".join(t.text or "" for t in child.iter(qn("w:t"))).strip()
        if not txt:
            continue
        has_tbl_bm = any(
            b.get(qn("w:name"), "").startswith("medpaper_tblnote_")
            for b in child.findall(qn("w:bookmarkStart"))
        )
        if has_tbl_bm:
            continue
        if txt.casefold() in ref_names and ref_idx is None:
            ref_idx = idx
        elif ref_idx is not None and txt.casefold() in leg_names and leg_idx is None:
            leg_idx = idx
            break
    if ref_idx is None or leg_idx is None:
        return []
    tail = [el for el in children[leg_idx:] if el.tag != qn("w:sectPr")]
    if not tail or any(el.tag == qn("w:tbl") for el in tail):
        return []
    for el in tail:
        body.remove(el)
    if tail[0].tag == qn("w:p"):
        _strip_leading_page_break(tail[0])
    return tail


def append_tables(doc, project: Path, entries: list[dict], style: dict, *, _mark_bookmarks: bool = True) -> None:
    from openpyxl import load_workbook
    detached_legends: list = []
    if _mark_bookmarks and entries:
        from .submissionlayout import figure_legends_position_policy
        leg_pos, _ = figure_legends_position_policy(project)
        if leg_pos == "after_tables":
            detached_legends = _detach_trailing_figure_legends(doc, project)
    bm_id = _next_bookmark_id(doc) if _mark_bookmarks else 0
    bm_seq = 0
    for entry in entries:
        source = _safe_path(project, entry["file"])[1]
        workbook = load_workbook(source, data_only=False)
        try:
            if entry["sheet"] not in workbook.sheetnames:
                raise ValueError(f"worksheet missing: {entry['sheet']}")
            sheet = workbook[entry["sheet"]]
            start = int(entry.get("header_start", 2))
            end = int(entry.get("header_end", start))
            ncol = int(entry.get("columns", sheet.max_column))
            if not 1 <= start <= end < sheet.max_row or ncol < 1 or ncol > sheet.max_column:
                raise ValueError("invalid header or column bounds")
            last = entry.get("body_end")
            if last is None:
                ruled = [r for r in range(end + 1, sheet.max_row + 1)
                         if all(sheet.cell(r, c).border.bottom.style for c in range(1, ncol + 1))]
                if len(ruled) != 1:
                    raise ValueError("ambiguous table/body boundary; declare body_end explicitly")
                last = ruled[0]
            last = int(last)
            if not end < last <= sheet.max_row:
                raise ValueError("invalid body_end")
            # No silent dropping of populated columns, title rows, or orphan notes.
            for row in sheet.iter_rows():
                if any(cell.value is not None for cell in row[ncol:]):
                    raise ValueError("populated columns fall outside the declared table")
            caption = str(entry.get("caption") or sheet.cell(1, 1).value or "").strip()
            if not caption or entry["id"].casefold() not in caption.casefold():
                raise ValueError("table caption must identify this table")
            notes = []
            for r in range(last + 1, sheet.max_row + 1):
                populated = [str(sheet.cell(r, c).value) for c in range(1, ncol + 1) if sheet.cell(r, c).value is not None]
                if len(populated) > 1:
                    raise ValueError("multiple populated cells after body_end; declare the complete body, do not discard data")
                notes.extend(populated)
            # Numeric XLSX display formats can change units/precision (0.12 shown as
            # 12%). Never silently publish raw storage values as formatted findings.
            for row in sheet.iter_rows(min_row=start, max_row=last, max_col=ncol):
                for cell in row:
                    if getattr(cell, "is_date", False) or (isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool)
                                        and cell.number_format not in {"General", "@"}):
                        raise ValueError(f"{cell.coordinate}: use explicit approved display text for formatted numbers/dates; do not change units or precision")
            values = [[sheet.cell(r, c).value for c in range(1, ncol + 1)] for r in range(start, last + 1)]
            import re
            from .journalspec import spelling, number_text
            profile = style.get("journal_profile", {})
            def display(value):
                if not isinstance(value, str): return value
                value = number_text(spelling(value, profile.get("spelling", "")), profile.get("number_format", {}))
                value = re.sub(r"([<≤>≥])\s+(\d)", lambda m: m[1]+"\u00a0"+m[2], value)
                return re.sub(r"\b(n)\s*=\s*(\d)|\b(95%)\s+(CI)\b", lambda m: (m[1]+"\u00a0=\u00a0"+m[2]) if m[1] else m[3]+"\u00a0"+m[4], value)
            values = [[display(value) for value in row] for row in values]
            if any(isinstance(value, str) and value.startswith("=") for row in values for value in row):
                raise ValueError("formula cells require an explicitly calculated value source; never render formulas as results")
            from openpyxl.utils import get_column_letter
            chars = [min(40, max(6, max(len(str(row[c] or "")) for row in values))) for c in range(ncol)]
            src_col_widths = []
            for c in range(ncol):
                dim = sheet.column_dimensions.get(get_column_letter(c + 1))
                w_val = float(dim.width) if (dim is not None and dim.width is not None and float(dim.width) > 0) else 0.0
                src_col_widths.append(w_val)
            estimated = sum(char * float(style["body_font_pt"]) * 10 + 216 for char in chars)
            portrait_width = Inches((8.5 if str(style["paper_size"]).upper() == "LETTER" else 8.2677) - 2 * float(style["margins_in"])).twips
            orientation = entry.get("orientation", "auto")
            if orientation == "auto":
                if getattr(sheet.page_setup, "orientation", None) == "landscape":
                    orientation = "landscape"
                else:
                    orientation = "landscape" if ncol > 7 or estimated > portrait_width else "portrait"
            section = doc.add_section(WD_SECTION_START.NEW_PAGE)
            _geometry(section, orientation, style)
            cap_p = doc.add_paragraph(caption)
            if _mark_bookmarks:
                bm_seq += 1
                _mark_table_note_bookmark(cap_p._p, bm_id, bm_seq, entry["id"])
                bm_id += 1
            table = doc.add_table(rows=last - start + 1, cols=ncol)
            table.autofit = False
            caption_node = OxmlElement("w:tblCaption")
            caption_node.set(qn("w:val"), "medpaper-threeline:" + entry["id"])
            table._tbl.tblPr.append(caption_node)
            # Explicit nil table borders prevent an Office table theme reappearing.
            borders = OxmlElement("w:tblBorders")
            for edge in ("top", "bottom", "left", "right", "insideH", "insideV"):
                node = OxmlElement(f"w:{edge}"); node.set(qn("w:val"), "nil"); borders.append(node)
            table._tbl.tblPr.append(borders)
            width = section.page_width.twips - section.left_margin.twips - section.right_margin.twips
            weights = [src_col_widths[c] if src_col_widths[c] > 0 else (chars[c] + 3) for c in range(ncol)]
            widths = [int(width * weight / sum(weights)) for weight in weights]
            widths[-1] += width - sum(widths)
            # Protect unbreakable medical tokens; grow their column before shrinking text.
            minimum = [max(len(token) for row in values for token in str(row[c] or "").split(" ") or [""]) * float(style["body_font_pt"]) * 10 + 180 for c in range(ncol)]
            if sum(minimum) > width: raise ValueError("unbreakable table tokens exceed page width; revise journal layout/header labels, never silently shrink or drop values")
            spare = width - sum(minimum)
            widths = [int(amount + spare * weight / sum(weights)) for amount, weight in zip(minimum, weights)]
            widths[-1] += width - sum(widths)
            for column, amount in zip(table.columns, widths):
                column.width = Twips(amount)
            align_map = {
                "left": WD_ALIGN_PARAGRAPH.LEFT,
                "center": WD_ALIGN_PARAGRAPH.CENTER,
                "centerContinuous": WD_ALIGN_PARAGRAPH.CENTER,
                "right": WD_ALIGN_PARAGRAPH.RIGHT,
            }
            for r, row in enumerate(values):
                for c, value in enumerate(row):
                    src_cell = sheet.cell(start + r, c + 1)
                    cell = table.cell(r, c)
                    cell.text = "" if value is None else str(value)
                    cell.width = Twips(widths[c])
                    paragraph = cell.paragraphs[0]
                    horiz = getattr(src_cell.alignment, "horizontal", None) if src_cell.alignment else None
                    paragraph.alignment = align_map.get(horiz, WD_ALIGN_PARAGRAPH.LEFT if c == 0 else WD_ALIGN_PARAGRAPH.CENTER)
                    indent_lvl = int(getattr(src_cell.alignment, "indent", 0) or 0) if src_cell.alignment else 0
                    if c == 0 and indent_lvl > 0:
                        paragraph.paragraph_format.left_indent = Inches(0.16 * min(indent_lvl, 4))
                    src_bold = bool(src_cell.font and src_cell.font.bold)
                    is_bold = (r <= end - start) or src_bold
                    for run in paragraph.runs:
                        run.bold = is_bold
                tr_pr = table.rows[r]._tr.get_or_add_trPr()
                if tr_pr.find(qn("w:cantSplit")) is None:
                    tr_pr.append(OxmlElement("w:cantSplit"))
                if r <= end - start and tr_pr.find(qn("w:tblHeader")) is None:
                    tr_pr.append(OxmlElement("w:tblHeader"))
            for merged in sheet.merged_cells.ranges:
                if merged.max_row < start or merged.min_row > last:
                    continue
                if (merged.min_row < start or merged.max_row > last or merged.max_col > ncol
                        or merged.min_row <= end < merged.max_row):
                    raise ValueError("merged cell crosses a header/body or table boundary")
                src_mcell = sheet.cell(merged.min_row, merged.min_col)
                value = src_mcell.value
                cell = table.cell(merged.min_row - start, merged.min_col - 1).merge(
                    table.cell(merged.max_row - start, merged.max_col - 1))
                cell.text = "" if value is None else str(display(value))
                m_horiz = getattr(src_mcell.alignment, "horizontal", None) if src_mcell.alignment else None
                cell.paragraphs[0].alignment = align_map.get(
                    m_horiz,
                    WD_ALIGN_PARAGRAPH.LEFT if merged.min_col == 1 and merged.max_col == 1 else WD_ALIGN_PARAGRAPH.CENTER,
                )
                m_bold = (merged.max_row <= end) or bool(src_mcell.font and src_mcell.font.bold)
                for run in cell.paragraphs[0].runs:
                    run.bold = m_bold
            for r, row in enumerate(table.rows):
                from docx.table import _Cell
                for tc in row._tr.tc_lst:
                    cell = _Cell(tc, table)
                    _border(cell, 12 if r == 0 else 0, 6 if r == end - start else 12 if r == len(values) - 1 else 0)
            for note in notes:
                note_p = doc.add_paragraph(note)
                if _mark_bookmarks:
                    bm_seq += 1
                    _mark_table_note_bookmark(note_p._p, bm_id, bm_seq, entry["id"])
                    bm_id += 1
        finally:
            workbook.close()
    if detached_legends:
        leg_section = doc.add_section(WD_SECTION_START.NEW_PAGE)
        _geometry(leg_section, "portrait", style)
        for elem in detached_legends:
            leg_section._sectPr.addprevious(elem)


def _next_bookmark_id(doc) -> int:
    max_id = 20000
    for node in doc.element.iter(qn("w:bookmarkStart")):
        raw = node.get(qn("w:id"), "")
        if raw.isdigit():
            max_id = max(max_id, int(raw))
    return max_id + 1


def _mark_table_note_bookmark(p_elem, bm_id: int, seq: int, tid: str) -> None:
    """Tag table caption/footnote paragraphs with an invisible bookmark for section word counting."""
    import re
    slug = re.sub(r"[^a-z0-9]+", "_", tid.casefold()).strip("_") or "tbl"
    name = f"medpaper_tblnote_{seq}_{slug}"[:40]
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:id"), str(bm_id))
    start.set(qn("w:name"), name)
    p_elem.insert(1 if p_elem.find(qn("w:pPr")) is not None else 0, start)
    end = OxmlElement("w:bookmarkEnd")
    end.set(qn("w:id"), str(bm_id))
    p_elem.append(end)


def _clone_clean_sectpr(sectpr):
    from copy import deepcopy
    cloned = deepcopy(sectpr)
    for tag in ("w:headerReference", "w:footerReference", "w:titlePg"):
        for node in list(cloned.findall(qn(tag))):
            cloned.remove(node)
    pg_num = cloned.find(qn("w:pgNumType"))
    if pg_num is not None:
        pg_num.attrib.pop(qn("w:start"), None)
    sec_type = cloned.find(qn("w:type"))
    if sec_type is None:
        sec_type = OxmlElement("w:type")
        cloned.insert(0, sec_type)
    sec_type.set(qn("w:val"), "nextPage")
    return cloned


def _attach_sectpr(p_elem, sectpr) -> None:
    ppr = p_elem.find(qn("w:pPr"))
    if ppr is None:
        ppr = OxmlElement("w:pPr")
        p_elem.insert(0, ppr)
    old = ppr.find(qn("w:sectPr"))
    if old is not None:
        ppr.remove(old)
    ppr.append(_clone_clean_sectpr(sectpr))


def _has_sectpr(elem) -> bool:
    if elem is None or elem.tag.rsplit("}", 1)[-1] != "p":
        return False
    ppr = elem.find(qn("w:pPr"))
    return ppr is not None and ppr.find(qn("w:sectPr")) is not None


def _table_total_twips(tbl_elem) -> int:
    grid = tbl_elem.find(qn("w:tblGrid"))
    if grid is None:
        return 0
    total = 0
    for col in grid.findall(qn("w:gridCol")):
        try:
            total += int(col.get(qn("w:w"), "0"))
        except ValueError:
            pass
    return total


def embed_tables_in_text(doc, project: Path, entries: list[dict], style: dict) -> None:
    """Insert native three-line tables inline ONLY when official guidelines explicitly mandate it.

    Wide tables generated in a landscape section are wrapped with clean portrait/landscape
    OOXML section breaks so they never overflow portrait page margins, while narrow portrait
    tables remain inline without forced page breaks.
    """
    import re
    from copy import deepcopy
    from docx import Document as _Doc

    scratch = _Doc()
    append_tables(scratch, project, entries, style, _mark_bookmarks=False)
    # append_tables adds one new section per entry (scratch.sections[1..N]).
    entry_sections = {}
    for idx_e, entry in enumerate(entries):
        if idx_e + 1 < len(scratch.sections):
            entry_sections[entry["id"].strip().casefold()] = scratch.sections[idx_e + 1]

    body_children = [el for el in scratch.element.body if el.tag.rsplit("}", 1)[-1] in {"p", "tbl"}]
    blocks: dict[str, list] = {}
    idx = 0
    while idx < len(body_children):
        el = body_children[idx]
        if el.tag.rsplit("}", 1)[-1] == "tbl":
            cap_node = el.find(qn("w:tblPr"))
            lbl = cap_node.find(qn("w:tblCaption")) if cap_node is not None else None
            val = lbl.get(qn("w:val"), "") if lbl is not None else ""
            tid = val.split(":", 1)[1].strip() if val.startswith("medpaper-threeline:") else ""
            group = []
            if idx > 0 and body_children[idx - 1].tag.rsplit("}", 1)[-1] == "p":
                prev_p = deepcopy(body_children[idx - 1])
                ppr = prev_p.find(qn("w:pPr"))
                if ppr is not None:
                    sect = ppr.find(qn("w:sectPr"))
                    if sect is not None:
                        ppr.remove(sect)
                if "".join(prev_p.itertext()).strip():
                    group.append(prev_p)
            group.append(deepcopy(el))
            j = idx + 1
            while j < len(body_children) and body_children[j].tag.rsplit("}", 1)[-1] == "p":
                note_p = deepcopy(body_children[j])
                ppr = note_p.find(qn("w:pPr"))
                sect = ppr.find(qn("w:sectPr")) if ppr is not None else None
                had_sect = sect is not None
                if had_sect:
                    ppr.remove(sect)
                elif j + 1 < len(body_children) and body_children[j + 1].tag.rsplit("}", 1)[-1] == "tbl":
                    break
                if "".join(note_p.itertext()).strip():
                    group.append(note_p)
                j += 1
                if had_sect:
                    break
            if tid:
                blocks[tid.casefold()] = group
            idx = j
        else:
            idx += 1

    # Build a clean portrait sectPr matching the main document geometry.
    portrait_ref_doc = _Doc()
    _geometry(portrait_ref_doc.sections[0], "portrait", style)
    portrait_sectpr = portrait_ref_doc.sections[0]._sectPr
    portrait_content_width = (
        portrait_ref_doc.sections[0].page_width.twips
        - portrait_ref_doc.sections[0].left_margin.twips
        - portrait_ref_doc.sections[0].right_margin.twips
    )

    ref_para = next((p for p in doc.paragraphs if p.text.strip().casefold() == "references"), None)
    last_after_anchor: dict = {}
    inserted_elems: set = set()
    bm_id = _next_bookmark_id(doc)
    bm_seq = 0

    for entry in entries:
        tid = entry["id"].strip()
        tkey = tid.casefold()
        elems = blocks.get(tkey, [])
        if not elems:
            continue

        for elem in elems:
            if elem.tag.rsplit("}", 1)[-1] == "p" and "".join(elem.itertext()).strip():
                bm_seq += 1
                _mark_table_note_bookmark(elem, bm_id, bm_seq, tid)
                bm_id += 1

        sec = entry_sections.get(tkey)
        tbl_elem = next((e for e in elems if e.tag.rsplit("}", 1)[-1] == "tbl"), None)
        tbl_width = _table_total_twips(tbl_elem) if tbl_elem is not None else 0
        needs_landscape = bool(
            (sec is not None and sec.orientation == WD_ORIENT.LANDSCAPE)
            or (tbl_width > portrait_content_width)
        )
        if needs_landscape:
            if sec is not None and sec.orientation == WD_ORIENT.LANDSCAPE:
                land_sectpr = sec._sectPr
            else:
                land_ref_doc = _Doc()
                _geometry(land_ref_doc.sections[0], "landscape", style)
                land_sectpr = land_ref_doc.sections[0]._sectPr
            # Attach landscape sectPr to the last paragraph of this table block (add trailing p if none).
            if elems[-1].tag.rsplit("}", 1)[-1] != "p":
                elems.append(OxmlElement("w:p"))
            _attach_sectpr(elems[-1], land_sectpr)

        target_p = None
        for p in doc.paragraphs:
            if p is ref_para:
                break
            if p._p in inserted_elems:
                continue
            if re.search(rf"\b{re.escape(tid)}\b", p.text, re.I):
                target_p = p
                break

        if target_p is not None:
            anchor = last_after_anchor.get(target_p._p, target_p._p)
            if needs_landscape:
                if anchor.tag.rsplit("}", 1)[-1] == "p":
                    if not _has_sectpr(anchor):
                        _attach_sectpr(anchor, portrait_sectpr)
                else:
                    bridge = OxmlElement("w:p")
                    _attach_sectpr(bridge, portrait_sectpr)
                    anchor.addnext(bridge)
                    inserted_elems.add(bridge)
                    anchor = bridge
            for elem in elems:
                anchor.addnext(elem)
                inserted_elems.add(elem)
                anchor = elem
            last_after_anchor[target_p._p] = anchor
        elif ref_para is not None:
            if needs_landscape:
                prev = ref_para._p.getprevious()
                if prev is not None and prev.tag.rsplit("}", 1)[-1] == "p":
                    if not _has_sectpr(prev):
                        _attach_sectpr(prev, portrait_sectpr)
                else:
                    bridge = OxmlElement("w:p")
                    _attach_sectpr(bridge, portrait_sectpr)
                    ref_para._p.addprevious(bridge)
                    inserted_elems.add(bridge)
            for elem in elems:
                ref_para._p.addprevious(elem)
                inserted_elems.add(elem)
        else:
            if needs_landscape:
                body_children_doc = [el for el in doc.element.body if el.tag.rsplit("}", 1)[-1] in {"p", "tbl"}]
                prev = body_children_doc[-1] if body_children_doc else None
                if prev is not None and prev.tag.rsplit("}", 1)[-1] == "p":
                    if not _has_sectpr(prev):
                        _attach_sectpr(prev, portrait_sectpr)
                else:
                    bridge = OxmlElement("w:p")
                    _attach_sectpr(bridge, portrait_sectpr)
                    doc.element.body.append(bridge)
                    inserted_elems.add(bridge)
            for elem in elems:
                doc.element.body.append(elem)
                inserted_elems.add(elem)


def table_problems(doc) -> list[str]:
    problems = []
    for table in doc.tables:
        label = table._tbl.tblPr.find(qn("w:tblCaption"))
        if label is None or not label.get(qn("w:val"), "").startswith("medpaper-threeline:"):
            continue
        rows = table.rows
        for index, row in enumerate(rows):
            header = row._tr.trPr is not None and row._tr.trPr.find(qn("w:tblHeader")) is not None
            next_header = index + 1 < len(rows) and rows[index + 1]._tr.trPr is not None and rows[index + 1]._tr.trPr.find(qn("w:tblHeader")) is not None
            from docx.table import _Cell
            for tc in row._tr.tc_lst:
                cell = _Cell(tc, table)
                borders = cell._tc.get_or_add_tcPr().find(qn("w:tcBorders"))
                expected = {"top": 12 if index == 0 else 0,
                            "bottom": 6 if header and not next_header else 12 if index == len(rows) - 1 else 0}
                for edge in ("top", "bottom", "left", "right", "insideH", "insideV"):
                    node = borders.find(qn("w:" + edge)) if borders is not None else None
                    size = expected.get(edge, 0)
                    if node is None or node.get(qn("w:val")) != ("single" if size else "nil") or (size and node.get(qn("w:sz")) != str(size)):
                        problems.append(f"{label.get(qn('w:val'))}: incorrect {edge} rule at row {index + 1}")
    return sorted(set(problems))
