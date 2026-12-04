"""Display-item placement and supplemental filename verification (v1.28+).

Rules enforced:
1. Default medical-journal convention when guidelines are silent:
   - Figures are NOT embedded in ``manuscript.docx``; they are uploaded as separate files and
     ``manuscript.docx`` keeps only ``# Figure legends`` at the end.
   - Main tables are placed AFTER ``# References``, each on its own separate page.
2. Override rule: switching figures or tables to ``embedded_in_text`` (or tables to
   ``separate_files_only``) is permitted ONLY when backed by a verified verbatim quote from the
   captured official journal guidelines — never by AI judgement.
3. Supplemental filenames must follow ``Supplemental_File_<N>_<Descriptive_Name>.<ext>``
   (e.g., ``Supplemental_File_1_Supplementary_Methods.docx``), numbered 1..K without gaps,
   rejecting terse labels like ``ESM1`` unless an official guideline quote mandates a literal
   machine filename pattern.
"""
from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .authorblock import verify_sourced_clause
from .packagefreeze import _safe_path

REQ_REL = "08_submission/submission_requirements.json"
MANIFEST_REL = "08_submission/bundle/manifest.json"
INTEGRATION_MS_REL = "08_submission/integration/full_manuscript.md"

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}

FENCE_RE = re.compile(r"```.*?```", re.S)
MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)|<img\b", re.I)
PIPE_DIVIDER_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$")
GRID_TABLE_RE = re.compile(r"^\s*\+[=-]{3,}(?:\+[=-]{3,})+\+\s*$", re.M)

SUPP_ROLES = {
    "supplementary",
    "supplementary_methods",
    "supplementary_tables",
    "supplementary_figures",
    "supp_table",
    "supp_tables",
    "supp_figure",
    "supp_figures",
    "supplement",
    "supplemental",
}
TERSE_SUPP_STEM_RE = re.compile(
    r"^(?:esm\d*|supp(?:lement(?:al|ary)?)?[_-]?\d*|appendix[_-]?\d*|s\d+|mmc\d+)$",
    re.I,
)
SUPP_FILENAME_RE = re.compile(
    r"^Supplemental_File_([1-9]\d*)_([A-Za-z0-9]+(?:_[A-Za-z0-9]+)*)\.([A-Za-z0-9]+)$"
)
GENERIC_SUPP_DESC_RE = re.compile(
    r"^(?:esm\d*|supp(?:lement(?:al|ary)?)?\d*|file\d*|doc(?:ument)?\d*|item\d*|appendix\d*|material\d*|data\d*|\d+)$",
    re.I,
)


def _load_plan(project: Path) -> dict:
    for rel in ("08_submission/integration/artifact_plan.json", "01_protocol/artifact_plan.json"):
        path = project / rel
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, json.JSONDecodeError):
                pass
    return {}


def figure_legends_position_policy(project: Path | None) -> tuple[str, list[str]]:
    """Return ('after_tables' | 'before_tables', problems); defaults to standard medical 'after_tables'."""
    pos = "after_tables"
    problems: list[str] = []
    if project is None:
        return pos, problems
    req_path = project / REQ_REL
    if not req_path.is_file():
        return pos, problems
    try:
        req = json.loads(req_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return pos, [f"{REQ_REL}: invalid JSON ({exc})"]
    dp = req.get("display_placement")
    if not isinstance(dp, dict):
        return pos, problems
    leg_cfg = dp.get("figure_legends", dp.get("figure_legends_position"))
    if leg_cfg is None:
        return pos, problems
    if leg_cfg == "after_tables" or (isinstance(leg_cfg, dict) and leg_cfg.get("mode", "after_tables") == "after_tables"):
        return "after_tables", problems
    if isinstance(leg_cfg, dict) and leg_cfg.get("mode") == "before_tables":
        problems.extend(verify_sourced_clause(project, leg_cfg, "display_placement.figure_legends"))
        return "before_tables", problems
    problems.append(
        "display_placement.figure_legends defaults to 'after_tables' (References -> Tables -> Figure legends); "
        "switching to 'before_tables' requires an object with mode='before_tables' and a verified verbatim official guideline quote"
    )
    return pos, problems


def display_placement_policy(project: Path) -> tuple[str, str, list[str]]:
    """Return (figures_mode, tables_mode, problems)."""
    figures_mode = "separate_files"
    tables_mode = "after_references"
    problems: list[str] = []

    req_path = project / REQ_REL
    if not req_path.is_file():
        return figures_mode, tables_mode, problems
    try:
        req = json.loads(req_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return figures_mode, tables_mode, [f"{REQ_REL}: invalid JSON ({exc})"]

    dp = req.get("display_placement")
    if dp is None:
        return figures_mode, tables_mode, problems
    if not isinstance(dp, dict):
        return figures_mode, tables_mode, ["display_placement must be an object when present"]

    fig_cfg = dp.get("figures")
    if fig_cfg is not None:
        if fig_cfg == "separate_files" or (isinstance(fig_cfg, dict) and fig_cfg.get("mode", "separate_files") == "separate_files"):
            figures_mode = "separate_files"
        elif isinstance(fig_cfg, dict) and fig_cfg.get("mode") == "embedded_in_text":
            figures_mode = "embedded_in_text"
            problems.extend(verify_sourced_clause(project, fig_cfg, "display_placement.figures"))
        else:
            problems.append(
                "display_placement.figures defaults to 'separate_files'; switching to 'embedded_in_text' "
                "requires an object with mode='embedded_in_text' and a verified verbatim official guideline quote"
            )

    tbl_cfg = dp.get("tables")
    if tbl_cfg is not None:
        if tbl_cfg == "after_references" or (isinstance(tbl_cfg, dict) and tbl_cfg.get("mode", "after_references") == "after_references"):
            tables_mode = "after_references"
        elif isinstance(tbl_cfg, dict) and tbl_cfg.get("mode") in {"embedded_in_text", "separate_files_only"}:
            tables_mode = str(tbl_cfg["mode"])
            problems.extend(verify_sourced_clause(project, tbl_cfg, "display_placement.tables"))
        else:
            problems.append(
                "display_placement.tables defaults to 'after_references'; switching to 'embedded_in_text' or "
                "'separate_files_only' requires an object with a verified verbatim official guideline quote"
            )

    _, leg_pos_problems = figure_legends_position_policy(project)
    problems.extend(leg_pos_problems)
    return figures_mode, tables_mode, problems


def markdown_display_problems(
    text: str,
    *,
    figures_mode: str = "separate_files",
    tables_mode: str = "after_references",
) -> list[str]:
    """Check Markdown manuscript source for unauthorized inline figures or body tables."""
    cleaned = FENCE_RE.sub(" ", text)
    problems: list[str] = []
    if figures_mode != "embedded_in_text" and MD_IMAGE_RE.search(cleaned):
        problems.append(
            "figures must not be embedded in manuscript Markdown unless official guidelines explicitly "
            "require inline figures; upload figures as separate files and retain only '# Figure legends'"
        )
    if tables_mode != "embedded_in_text":
        before_refs = re.split(r"(?mi)^#\s+References\s*$", cleaned)[0]
        if (
            any(PIPE_DIVIDER_RE.match(line) for line in before_refs.splitlines())
            or re.search(r"<table\b", before_refs, re.I)
            or GRID_TABLE_RE.search(before_refs)
        ):
            problems.append(
                "tables must not be embedded in the manuscript body before References unless official "
                "guidelines explicitly require inline tables; append native three-line tables after References"
            )
    return problems


def docx_embedded_media_problems(docx_path: Path, *, allow_embedded_figures: bool = False) -> list[str]:
    """Verify embedded image/media integrity according to the active journal placement policy."""
    try:
        with zipfile.ZipFile(docx_path) as zf:
            media = [n for n in zf.namelist() if n.startswith("word/media/")]
            doc_xml = zf.read("word/document.xml")
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        return [f"{docx_path.name}: unreadable DOCX ({exc})"]

    try:
        root = ET.fromstring(doc_xml)
    except ET.ParseError as exc:
        return [f"{docx_path.name}: invalid document.xml ({exc})"]

    has_drawing = any(
        node.tag.rsplit("}", 1)[-1] in {"drawing", "pict", "imagedata"}
        for node in root.iter()
    )
    if allow_embedded_figures:
        if media and not has_drawing:
            return [
                f"{docx_path.name}: {len(media)} image file(s) exist in word/media/ but zero "
                "<w:drawing>/<w:pict> references remain in word/document.xml; embedded figures were stripped"
            ]
        return []
    if media or has_drawing:
        return [
            f"{docx_path.name}: embedded image/figure found in main manuscript; figures must be uploaded "
            "as separate files with only '# Figure legends' in the manuscript unless official guidelines "
            "explicitly mandate inline figures"
        ]
    return []


def _paragraph_has_page_or_section_break(p_elem: ET.Element) -> bool:
    ppr = p_elem.find("w:pPr", NS)
    if ppr is not None and ppr.find("w:sectPr", NS) is not None:
        return True
    for br in p_elem.findall(".//w:br", NS):
        if br.get(f"{{{W_NS}}}type") == "page":
            return True
    return False


def docx_table_placement_problems(
    docx_path: Path,
    project: Path | None = None,
    *,
    tables_mode: str = "after_references",
    check_planned_main_tables: bool = False,
) -> list[str]:
    """Verify table placement inside manuscript DOCX according to journal policy."""
    try:
        with zipfile.ZipFile(docx_path) as zf:
            root = ET.fromstring(zf.read("word/document.xml"))
    except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError) as exc:
        return [f"{docx_path.name}: cannot inspect table placement ({exc})"]

    body = root.find("w:body", NS)
    if body is None:
        return [f"{docx_path.name}: missing w:body"]

    from .figurelegends import figure_legends_heading_aliases, references_heading_aliases
    ref_aliases = references_heading_aliases(project)
    leg_aliases = figure_legends_heading_aliases(project)

    children = list(body)
    ref_index: int | None = None
    leg_index: int | None = None
    table_indices: list[int] = []
    table_ids: list[str] = []

    for idx, elem in enumerate(children):
        local = elem.tag.rsplit("}", 1)[-1]
        if local == "p":
            txt = "".join(t.text or "" for t in elem.findall(".//w:t", NS)).strip()
            has_tbl_bm = any(
                b.get(f"{{{W_NS}}}name", "").startswith("medpaper_tblnote_")
                for b in elem.findall("w:bookmarkStart", NS)
            )
            if not has_tbl_bm and txt.casefold() in ref_aliases and ref_index is None:
                ref_index = idx
            elif not has_tbl_bm and ref_index is not None and txt.casefold() in leg_aliases and leg_index is None:
                leg_index = idx
        elif local == "tbl":
            table_indices.append(idx)
            cap = elem.find("w:tblPr/w:tblCaption", NS)
            val = cap.get(f"{{{W_NS}}}val", "") if cap is not None else ""
            if val.startswith("medpaper-threeline:"):
                table_ids.append(val.split(":", 1)[1].strip())

    problems: list[str] = []
    if tables_mode == "separate_files_only":
        if table_indices:
            problems.append(
                f"{docx_path.name}: journal rule requires tables as separate files only, "
                f"but {len(table_indices)} table(s) appear inside manuscript.docx"
            )
        return problems

    if tables_mode == "embedded_in_text":
        if check_planned_main_tables and project is not None:
            planned_main = [
                str(item.get("id", "")).strip()
                for item in _load_plan(project).get("main_tables", [])
                if str(item.get("id", "")).strip()
            ]
            if planned_main and not table_indices:
                problems.append(
                    f"{docx_path.name}: display_placement.tables is 'embedded_in_text' "
                    "but no tables are embedded in manuscript.docx"
                )
        return problems

    # Default medical-journal rule: tables_mode == "after_references", one table per page.
    if table_indices:
        if ref_index is None:
            problems.append(f"{docx_path.name}: contains table(s) without a preceding References section")
        else:
            before_ref = [i for i in table_indices if i < ref_index]
            if before_ref:
                problems.append(
                    f"{docx_path.name}: {len(before_ref)} table(s) appear before References; "
                    "main tables must be placed after References unless official guidelines explicitly require inline tables"
                )
            # First table after References must be separated from preceding text by a page/section break.
            after_ref = [i for i in table_indices if i > ref_index]
            if after_ref:
                first_tbl = after_ref[0]
                has_initial_break = any(
                    children[k].tag.rsplit("}", 1)[-1] == "p" and _paragraph_has_page_or_section_break(children[k])
                    for k in range(ref_index, first_tbl)
                )
                if not has_initial_break:
                    problems.append(
                        f"{docx_path.name}: first table after References does not start on a new page"
                    )
                for prev_tbl, next_tbl in zip(after_ref, after_ref[1:]):
                    has_between_break = any(
                        children[k].tag.rsplit("}", 1)[-1] == "p" and _paragraph_has_page_or_section_break(children[k])
                        for k in range(prev_tbl + 1, next_tbl)
                    )
                    if not has_between_break:
                        problems.append(
                            f"{docx_path.name}: multiple tables share a page; each table after References must occupy its own page"
                        )
            if leg_index is not None:
                leg_pos, _ = figure_legends_position_policy(project)
                if leg_pos == "after_tables":
                    after_leg = [i for i in table_indices if i > leg_index]
                    if after_leg:
                        problems.append(
                            f"{docx_path.name}: {len(after_leg)} table(s) appear after Figure legends; "
                            "standard medical manuscript order is References -> Tables -> Figure legends "
                            "(rebuild via tools/manuscript/build_docx.py)"
                        )
                elif leg_pos == "before_tables":
                    before_leg = [i for i in table_indices if ref_index < i < leg_index]
                    if before_leg:
                        problems.append(
                            f"{docx_path.name}: journal rule requires Figure legends before Tables, "
                            f"but {len(before_leg)} table(s) precede Figure legends"
                        )

    if check_planned_main_tables and project is not None:
        planned_main = [
            str(item.get("id", "")).strip()
            for item in _load_plan(project).get("main_tables", [])
            if str(item.get("id", "")).strip()
        ]
        if planned_main:
            found_cf = {tid.casefold() for tid in table_ids}
            missing = [tid for tid in planned_main if tid.casefold() not in found_cf]
            if missing:
                problems.append(
                    f"{docx_path.name}: planned main table(s) missing after References ({', '.join(missing)}); "
                    "pass --tables-json to build_docx.py so each main table appears on its own page after References"
                )
    return problems


def verify_display_placement(project: Path, stage_id: str) -> list[str]:
    """Stage gate helper enforcing figure and table placement across S20-S25."""
    figures_mode, tables_mode, problems = display_placement_policy(project)
    if stage_id == "S20_journal":
        return problems

    ms_md = project / INTEGRATION_MS_REL
    if ms_md.is_file():
        problems.extend(
            markdown_display_problems(
                ms_md.read_text(encoding="utf-8", errors="replace"),
                figures_mode=figures_mode,
                tables_mode=tables_mode,
            )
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

    ms_docx: Path | None = None
    separate_figure_uploads = 0
    for item in manifest.get("items", []):
        if item.get("upload", True) is False:
            continue
        role = str(item.get("role", "")).strip().casefold()
        raw = str(item.get("file", "")).strip()
        if not raw:
            continue
        try:
            _, resolved = _safe_path(project, raw)
        except ValueError as exc:
            problems.append(str(exc))
            continue
        if role == "manuscript" and resolved.suffix.lower() == ".docx" and resolved.is_file():
            ms_docx = resolved
        if role in {"figure", "figures", "main_figure", "main_figures"} or (
            resolved.suffix.lower() in {".pdf", ".tif", ".tiff", ".eps", ".png", ".jpg", ".jpeg"}
            and role not in SUPP_ROLES
        ):
            separate_figure_uploads += 1

    if ms_docx is None:
        problems.append("manifest lacks a built manuscript DOCX")
        return problems

    problems.extend(
        docx_embedded_media_problems(ms_docx, allow_embedded_figures=(figures_mode == "embedded_in_text"))
    )
    problems.extend(
        docx_table_placement_problems(
            ms_docx,
            project,
            tables_mode=tables_mode,
            check_planned_main_tables=(tables_mode == "after_references"),
        )
    )

    plan = _load_plan(project)
    planned_main_figs = [f for f in plan.get("main_figures", []) if str(f.get("id", "")).strip()]
    if figures_mode == "separate_files" and planned_main_figs and separate_figure_uploads < len(planned_main_figs):
        problems.append(
            f"planned {len(planned_main_figs)} main figure(s) must be listed as separate upload files in manifest.json "
            f"(found {separate_figure_uploads})"
        )
    problems.extend(verify_supplementary_figures_package(project, manifest))
    return problems


def _extract_supp_legend_text_check(full_text: str, planned_supp_ids: list[str], label: str) -> list[str]:
    """Verify every planned supplementary figure ID and >=40-char legend body appears in extracted container text."""
    from .figurelegends import canon_figure_id
    problems: list[str] = []
    compact = re.sub(r"\s+", " ", full_text)
    # Match any supplementary figure label start inside extracted DOCX/PDF text
    pat = re.compile(
        r"(?i)\b((?:supplementary\s+|supplemental\s+|suppl\.?\s+)?(?:e[- ]?fig(?:ure)?\.?\s*\d+|fig(?:ure)?\.?\s*s\d+))\b[.:)]?\s*"
    )
    matches = list(pat.finditer(compact))
    found_bodies: dict[str, int] = {}
    for idx, m in enumerate(matches):
        cid = canon_figure_id(m.group(1))
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(compact)
        seg = compact[m.end():end].strip()
        found_bodies[cid] = max(found_bodies.get(cid, 0), len(seg))
    for fid in planned_supp_ids:
        cid = canon_figure_id(fid)
        if cid not in found_bodies:
            problems.append(f"{label}: missing legend for {fid} inside the supplementary figures file")
        elif found_bodies[cid] < 30:
            problems.append(f"{label}: legend for {fid} inside the supplementary figures file is too short/empty")
    return problems


def verify_supplementary_figures_package(project: Path, manifest: dict | None = None) -> list[str]:
    """Ensure all planned supplementary figures and their legends live together in ONE .docx or .pdf upload."""
    plan = _load_plan(project)
    planned_supp = [str(f.get("id", "")).strip() for f in plan.get("supp_figures", []) if str(f.get("id", "")).strip()]
    if not planned_supp:
        return []

    req_path = project / REQ_REL
    if req_path.is_file():
        try:
            req = json.loads(req_path.read_text(encoding="utf-8"))
            dp = req.get("display_placement") if isinstance(req.get("display_placement"), dict) else {}
            sf_cfg = dp.get("supp_figures")
            if isinstance(sf_cfg, dict) and sf_cfg.get("mode") == "separate_files":
                quote_errs = verify_sourced_clause(project, sf_cfg, "display_placement.supp_figures")
                if not quote_errs:
                    return []
                return quote_errs
        except (OSError, json.JSONDecodeError):
            pass

    if manifest is None:
        mpath = project / MANIFEST_REL
        if not mpath.is_file():
            return [f"{MANIFEST_REL} missing"]
        manifest = json.loads(mpath.read_text(encoding="utf-8"))

    dedicated: list[Path] = []
    combined_fallbacks: list[Path] = []
    problems: list[str] = []
    for item in manifest.get("items", []):
        if item.get("upload", True) is False:
            continue
        role = str(item.get("role", "")).strip().casefold()
        raw = str(item.get("file", "")).strip()
        if not raw:
            continue
        try:
            _, resolved = _safe_path(project, raw)
        except ValueError as exc:
            problems.append(str(exc))
            continue
        stem_cf = resolved.stem.casefold()
        is_explicit_supp_fig = (
            role in {"supplementary_figures", "supp_figures", "supp_figure"}
            or any(tok in stem_cf for tok in ("supplementary_figure", "supplemental_figure", "supp_figure", "supp_fig", "figure_s", "fig_s", "efigure"))
        )
        if is_explicit_supp_fig:
            dedicated.append(resolved)
        elif role in {"supplementary", "supplement", "supplemental"} and resolved.suffix.lower() in {".docx", ".pdf"} and "method" not in stem_cf and "table" not in stem_cf:
            combined_fallbacks.append(resolved)

    candidates = dedicated or combined_fallbacks
    if not candidates:
        problems.append(
            f"planned {len(planned_supp)} supplementary figure(s) ({', '.join(planned_supp)}) must be compiled together "
            "with their figure legends into a single .docx or .pdf upload (use tools/figures/build_supp_figures.py)"
        )
        return problems
    if len(candidates) > 1:
        problems.append(
            f"all supplementary figures must be combined into ONE .docx or .pdf file with their legends, "
            f"found {len(candidates)} separate files ({', '.join(p.name for p in candidates[:5])})"
        )
        return problems

    target_file = candidates[0]
    ext = target_file.suffix.lower()
    if ext not in {".docx", ".pdf"}:
        problems.append(
            f"{target_file.name}: supplementary figures must be packaged in a single .docx or .pdf file containing "
            f"both images and legends (got {ext})"
        )
        return problems
    if not target_file.is_file():
        problems.append(f"supplementary figures package missing on disk: {target_file.name}")
        return problems

    if ext == ".docx":
        try:
            with zipfile.ZipFile(target_file) as zf:
                media = [n for n in zf.namelist() if n.startswith("word/media/")]
                root = ET.fromstring(zf.read("word/document.xml"))
        except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError) as exc:
            return problems + [f"{target_file.name}: invalid DOCX ({exc})"]
        drawings = sum(1 for node in root.iter() if node.tag.rsplit("}", 1)[-1] in {"drawing", "pict", "imagedata"})
        if len(media) < len(planned_supp) or drawings < len(planned_supp):
            problems.append(
                f"{target_file.name}: expected all {len(planned_supp)} supplementary figure image(s) embedded, "
                f"found {min(len(media), drawings)}"
            )
        txt = "\n".join("".join(t.text or "" for t in p.findall(".//w:t", NS)) for p in root.findall(".//w:p", NS))
        problems.extend(_extract_supp_legend_text_check(txt, planned_supp, target_file.name))
    else:
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(target_file))
            if len(reader.pages) < 1:
                problems.append(f"{target_file.name}: supplementary figures PDF has 0 pages")
            img_count = 0
            page_texts: list[str] = []
            for page in reader.pages:
                page_texts.append(page.extract_text() or "")
                try:
                    img_count += len(page.images)
                except Exception:
                    res = page.get("/Resources") or {}
                    xobj = res.get("/XObject") if hasattr(res, "get") else None
                    if xobj:
                        img_count += len(xobj)
            if img_count < len(planned_supp):
                problems.append(
                    f"{target_file.name}: expected all {len(planned_supp)} supplementary figure image(s) in PDF, "
                    f"found {img_count}"
                )
            problems.extend(_extract_supp_legend_text_check("\n".join(page_texts), planned_supp, target_file.name))
        except ImportError:
            pass
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{target_file.name}: invalid supplementary figures PDF ({exc})")
    return problems


def _is_supplemental_item(role: str, filename: str) -> bool:
    role_cf = role.strip().casefold()
    if role_cf in SUPP_ROLES:
        return True
    stem = Path(filename).stem
    if TERSE_SUPP_STEM_RE.match(stem) or stem.lower().startswith(("supplemental_", "supplementary_")):
        return True
    return False


def supplemental_filename_problems(project: Path, manifest: dict | None = None) -> list[str]:
    """Validate Supplemental_File_<N>_<Description>.<ext> naming on all supplemental uploads."""
    if manifest is None:
        manifest_path = project / MANIFEST_REL
        if not manifest_path.is_file():
            return [f"{MANIFEST_REL} missing"]
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return [f"{MANIFEST_REL}: invalid JSON ({exc})"]

    problems: list[str] = []
    custom_regex: re.Pattern[str] | None = None
    req_path = project / REQ_REL
    if req_path.is_file():
        try:
            req = json.loads(req_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            req = {}
        rule = req.get("supplemental_filename_rule")
        if rule is not None:
            rule_problems = verify_sourced_clause(project, rule, "supplemental_filename_rule")
            if rule_problems:
                problems.extend(rule_problems)
            else:
                pat = str(rule.get("pattern", "")).strip()
                if not pat:
                    problems.append("supplemental_filename_rule.pattern must be a non-empty regex")
                else:
                    try:
                        custom_regex = re.compile(pat)
                    except re.error as exc:
                        problems.append(f"supplemental_filename_rule.pattern invalid regex ({exc})")

    numbers: list[int] = []
    seen_names: set[str] = set()
    for item in manifest.get("items", []):
        if item.get("upload", True) is False:
            continue
        role = str(item.get("role", "")).strip()
        raw = str(item.get("file", "")).strip()
        if not raw:
            continue
        name = Path(raw).name
        if not _is_supplemental_item(role, name):
            continue
        if name.casefold() in seen_names:
            problems.append(f"duplicate supplemental upload filename: {name}")
        seen_names.add(name.casefold())

        if custom_regex is not None:
            if not custom_regex.match(name):
                problems.append(f"{name}: does not match journal-mandated supplemental_filename_rule pattern")
            continue

        match = SUPP_FILENAME_RE.match(name)
        if not match:
            problems.append(
                f"{name}: supplemental upload must be named 'Supplemental_File_<N>_<Specific_Description>.<ext>' "
                "(e.g. 'Supplemental_File_1_Supplementary_Methods.docx'), never terse names like 'ESM1' or unnumbered files"
            )
            continue
        num = int(match.group(1))
        desc = match.group(2)
        numbers.append(num)
        if len(desc) < 5 or GENERIC_SUPP_DESC_RE.match(desc):
            problems.append(
                f"{name}: supplemental description {desc!r} is too terse or generic; state what the file contains "
                "(e.g. 'Supplementary_Methods', 'Supplementary_Tables', 'Supplementary_Figures')"
            )

    if custom_regex is None and numbers:
        if len(set(numbers)) != len(numbers):
            problems.append(f"supplemental file numbers contain duplicates: {sorted(numbers)}")
        elif sorted(numbers) != list(range(1, len(numbers) + 1)):
            problems.append(
                f"supplemental file numbers must be sequential 1..{len(numbers)} without gaps (got {sorted(numbers)})"
            )
    return problems
