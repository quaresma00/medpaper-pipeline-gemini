#!/usr/bin/env python3
"""Compile all planned supplementary figures and their legends into a single DOCX or PDF."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from wfcore.figurelegends import canon_figure_id, parse_legend_blocks  # noqa: E402
from wfcore.packagefreeze import _safe_path, _sha256  # noqa: E402


def project_root() -> Path:
    raw = os.environ.get("MEDPAPER_PROJECT")
    return Path(raw).resolve() if raw else ROOT / "project"


def _resolve_plan_path(project: Path, explicit: Path | None = None) -> Path:
    if explicit is not None:
        return explicit.resolve() if explicit.is_absolute() else (project / explicit).resolve()
    for rel in ("08_submission/integration/artifact_plan.json", "01_protocol/artifact_plan.json"):
        cand = project / rel
        if cand.is_file():
            return cand
    raise FileNotFoundError("artifact_plan.json not found in 08_submission/integration/ or 01_protocol/")


def _resolve_legends_paths(project: Path, explicit: Path | None = None) -> list[Path]:
    if explicit is not None:
        p = explicit.resolve() if explicit.is_absolute() else (project / explicit).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"legends file not found: {p}")
        return [p]
    found: list[Path] = []
    for rel in (
        "08_submission/integration/supplementary_figure_legends.md",
        "08_submission/integration/figure_legends.md",
        "05_figures/legends.md",
    ):
        cand = project / rel
        if cand.is_file():
            found.append(cand)
    if not found:
        raise FileNotFoundError("no figure legends Markdown file found under 08_submission/integration/ or 05_figures/")
    return found


def _collect_supp_items(project: Path, plan_path: Path, legend_paths: list[Path]) -> tuple[list[dict], list[Path]]:
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    supp_entries = plan.get("supp_figures", [])
    if not supp_entries:
        raise ValueError(f"no supp_figures declared in {plan_path}")

    legend_map: dict[str, tuple[str, str, Path]] = {}
    for lpath in legend_paths:
        for block in parse_legend_blocks(lpath.read_text(encoding="utf-8", errors="replace")):
            cid = block["canon_id"]
            if cid not in legend_map and block["body_text"].strip():
                legend_map[cid] = (block["raw_id"], block["body_text"].strip(), lpath)

    items: list[dict] = []
    consumed_sources: list[Path] = [plan_path]
    used_legend_files: set[Path] = set()
    for entry in supp_entries:
        fid = str(entry.get("id", "")).strip()
        if not fid:
            raise ValueError("supp_figures entry is missing 'id'")
        cid = canon_figure_id(fid)
        raw_img = str(entry.get("file") or entry.get("png") or entry.get("tiff") or "").strip()
        if not raw_img:
            raise ValueError(f"{fid}: missing rendered image path ('file') in {plan_path.name}")
        _, img_path = _safe_path(project, raw_img)
        if not img_path.is_file():
            raise FileNotFoundError(f"{fid}: rendered image file missing -> {img_path}")
        if cid not in legend_map:
            raise ValueError(
                f"{fid}: missing supplementary figure legend in {', '.join(p.name for p in legend_paths)}"
            )
        _, legend_body, used_lpath = legend_map[cid]
        clean_body = re.sub(r"\s+", " ", legend_body).strip()
        if len(clean_body) < 40:
            raise ValueError(f"{fid}: supplementary figure legend is too short ({len(clean_body)} chars; need >= 40)")
        used_legend_files.add(used_lpath)
        consumed_sources.append(img_path)
        items.append({
            "id": fid,
            "canon_id": cid,
            "image_path": img_path,
            "legend_body": clean_body,
        })
    consumed_sources.extend(sorted(used_legend_files))
    return items, consumed_sources


def _build_docx_supplement(
    items: list[dict],
    output_candidate: Path,
    style: dict,
    title: str,
) -> None:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches
    from PIL import Image
    from manuscript.build_docx import audit_docx, normalize_docx

    doc = Document()
    paper = str(style.get("paper_size", "A4")).upper()
    page_w_in, page_h_in = (8.5, 11.0) if paper == "LETTER" else (8.2677, 11.6929)
    margin_in = float(style.get("margins_in", 1.0))
    usable_w = max(3.5, page_w_in - 2.0 * margin_in)
    max_img_h = max(3.5, (page_h_in - 2.0 * margin_in) * 0.64)

    title_p = doc.add_paragraph(title)
    title_p.style = doc.styles["Title"]

    for idx, item in enumerate(items):
        print(f"[supp-figures {idx + 1}/{len(items)}] Embedding {item['id']} ({item['image_path'].name}) into DOCX...", flush=True)
        img_p = doc.add_paragraph()
        img_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if idx > 0:
            br_run = img_p.add_run()
            br = OxmlElement("w:br")
            br.set(qn("w:type"), "page")
            br_run._r.append(br)
        with Image.open(item["image_path"]) as im:
            px_w, px_h = im.size
        aspect = (px_h / px_w) if px_w > 0 else 0.75
        target_w = usable_w
        target_h = target_w * aspect
        if target_h > max_img_h:
            target_h = max_img_h
            target_w = target_h / aspect if aspect > 0 else usable_w
        pic_run = img_p.add_run()
        pic_run.add_picture(str(item["image_path"]), width=Inches(target_w))

        leg_p = doc.add_paragraph()
        lead_label = item["id"].rstrip(".") + ". "
        r_bold = leg_p.add_run(lead_label)
        r_bold.bold = True
        leg_p.add_run(item["legend_body"])

    doc.save(output_candidate)
    normalize_docx(output_candidate, style, "supplementary_figures")
    problems = audit_docx(output_candidate, style, "supplementary_figures")
    if problems:
        raise ValueError("Supplementary Figures DOCX audit failed: " + "; ".join(problems))


def _build_pdf_supplement(
    items: list[dict],
    output_candidate: Path,
    style: dict,
    title: str,
) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages
    from PIL import Image
    from wfcore.determinism import normalize as normalize_container

    paper = str(style.get("paper_size", "A4")).upper()
    page_w_in, page_h_in = (8.5, 11.0) if paper == "LETTER" else (8.27, 11.69)

    with plt.rc_context({"pdf.fonttype": 42, "ps.fonttype": 42, "font.family": "serif"}):
        with PdfPages(output_candidate) as pdf:
            for idx, item in enumerate(items):
                print(f"[supp-figures {idx + 1}/{len(items)}] Rendering {item['id']} ({item['image_path'].name}) into PDF...", flush=True)
                fig = plt.figure(figsize=(page_w_in, page_h_in), dpi=300)
                top_y = 0.93
                if idx == 0 and title.strip():
                    fig.text(0.5, 0.955, title.strip(), ha="center", va="top", fontsize=14, fontweight="bold")
                    top_y = 0.91

                img_ax = fig.add_axes([0.09, 0.34, 0.82, top_y - 0.35])
                img_ax.axis("off")
                with Image.open(item["image_path"]) as im:
                    rgb = im.convert("RGB")
                    img_ax.imshow(rgb, interpolation="lanczos")

                full_caption = f"{item['id'].rstrip('.')}. {item['legend_body']}"
                wrapped = "\n".join(textwrap.wrap(full_caption, width=92, break_long_words=False, break_on_hyphens=False))
                fig.text(
                    0.09,
                    0.31,
                    wrapped,
                    ha="left",
                    va="top",
                    fontsize=10.5,
                    linespacing=1.38,
                )
                fig.text(0.5, 0.035, str(idx + 1), ha="center", va="bottom", fontsize=9.5)
                pdf.savefig(fig, dpi=300)
                plt.close(fig)
    normalize_container(output_candidate)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Compile all planned supplementary figures and their figure legends into one unified DOCX or PDF."
    )
    ap.add_argument("--output", type=Path, required=True, help="Output .docx or .pdf path (e.g. Supplemental_File_2_Supplementary_Figures.docx)")
    ap.add_argument("--format", choices=["docx", "pdf"], default=None, help="Output container format (inferred from --output suffix by default)")
    ap.add_argument("--style-config", type=Path, default=None, help="Path to 08_submission/docx_style.json")
    ap.add_argument("--plan", type=Path, default=None, help="Optional explicit artifact_plan.json path")
    ap.add_argument("--legends", type=Path, default=None, help="Optional explicit supplementary legends Markdown path")
    ap.add_argument("--title", default="Supplementary Figures", help="Document heading title")
    ap.add_argument("--project", type=Path, default=None, help="Optional explicit project root")
    args = ap.parse_args(argv)

    project = args.project.resolve() if args.project else project_root()
    out_path = args.output.resolve() if args.output.is_absolute() else (Path.cwd() / args.output).resolve()
    fmt = args.format or out_path.suffix.lower().lstrip(".")
    if fmt not in {"docx", "pdf"}:
        print("build_supp_figures: --output must end with .docx or .pdf (or pass --format docx|pdf)", file=sys.stderr)
        return 2

    from wfcore.dependencies import guard_build
    from wfcore.journalcontext import build_identity, enabled as jc_enabled, guard as guard_journal
    from wfcore.revision import guard_outputs, record_build

    try:
        guard_build(project)
        if jc_enabled(project):
            guard_journal(project)
        journal_id_before = build_identity(project) if jc_enabled(project) else None
        guard_outputs(project, [out_path])

        plan_path = _resolve_plan_path(project, args.plan)
        legend_paths = _resolve_legends_paths(project, args.legends)
        items, consumed_sources = _collect_supp_items(project, plan_path, legend_paths)

        style_path = args.style_config
        if style_path is None:
            default_style = project / "08_submission/docx_style.json"
            if default_style.is_file():
                style_path = default_style
        if style_path is not None:
            style_path = style_path.resolve() if style_path.is_absolute() else (Path.cwd() / style_path).resolve()
            from manuscript.build_docx import load_style
            style = load_style(style_path)
            consumed_sources.append(style_path)
        else:
            style = {
                "font_family": "Times New Roman",
                "body_font_pt": 12,
                "title_font_pt": 14,
                "section_heading_font_pt": 12,
                "subsection_heading_font_pt": 12,
                "line_spacing": 2.0,
                "paragraph_spacing_after_pt": 0,
                "margins_in": 1.0,
                "paper_size": "A4",
                "all_text_black": True,
                "external_hyperlinks": False,
                "journal_project": str(project),
                "journal_profile": {},
            }

        for extra_cfg in ("08_submission/target_journal.json", "08_submission/submission_requirements.json"):
            cfg_p = project / extra_cfg
            if cfg_p.is_file():
                consumed_sources.append(cfg_p)

        before_hashes = {p: _sha256(p) for p in consumed_sources if p.is_file()}
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="medpaper-suppfigs-", dir=out_path.parent) as tmp_dir:
            candidate = Path(tmp_dir) / out_path.name
            if fmt == "docx":
                _build_docx_supplement(items, candidate, style, args.title)
            else:
                _build_pdf_supplement(items, candidate, style, args.title)
            if any(not p.is_file() or _sha256(p) != h for p, h in before_hashes.items()):
                raise ValueError("input changed during supplementary figures build; output not written")
            if journal_id_before is not None and journal_id_before != build_identity(project):
                raise ValueError("journal context changed during build; output not written")
            candidate.replace(out_path)

        observed = [
            *consumed_sources,
            Path(__file__).resolve(),
            ROOT / "tools/wfcore/figurelegends.py",
            ROOT / "tools/manuscript/build_docx.py",
        ]
        observed = [p for p in dict.fromkeys(observed) if p.is_file()]
        record_build(
            project,
            out_path,
            observed,
            entrypoints=[plan_path, *legend_paths[:1]],
            tool="tools/figures/build_supp_figures.py",
            parameters={
                "format": fmt,
                "title": args.title,
                "style": str(style_path or ""),
                "figures": [it["id"] for it in items],
            },
        )
        print(f"compiled {len(items)} supplementary figure(s) + legends -> {out_path}", flush=True)
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"build_supp_figures failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
