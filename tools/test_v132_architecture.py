#!/usr/bin/env python3
"""Regression suite for v1.32.0 universal clinical workflow & display architecture."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))


class V132ArchitectureTests(unittest.TestCase):
    def test_01_multi_source_reference_provenance_and_tamper_rejection(self) -> None:
        print("[1/6] Testing multi-track PubMed + Crossref DOI + R citation provenance...", flush=True)
        from pubmed import build_library as bl
        from pubmed import eutils as eu
        from pubmed import verify as vf
        from wfcore import refproof, registry
        from wfcore.checks import Ctx, get, load_all
        from wfcore.state import State

        load_all()
        pipe = registry.load()

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "project"
            (proj / "06_refs/cache").mkdir(parents=True)
            st = State(proj, ".wf").create("medpaper", pipe.meta["version"], "S13_reflib")

            # 1) PubMed XML fixture
            pm_xml = (
                b'<?xml version="1.0"?><PubmedArticleSet><PubmedArticle><MedlineCitation>'
                b'<PMID>33445566</PMID><Article><Journal><JournalIssue><PubDate><Year>2024</Year>'
                b'</PubDate></JournalIssue><Title>Journal of Clinical Oncology</Title></Journal>'
                b'<ArticleTitle>Prospective multicenter survival cohort.</ArticleTitle>'
                b'<Abstract><AbstractText>Patients were followed prospectively for 36 months.</AbstractText></Abstract>'
                b'<AuthorList><Author><LastName>Adams</LastName><ForeName> Clara</ForeName><Initials>C</Initials></Author></AuthorList>'
                b'</Article></MedlineCitation><PubmedData><ArticleIdList>'
                b'<ArticleId IdType="doi">10.1200/jco.2024.01</ArticleId>'
                b'</ArticleIdList></PubmedData></PubmedArticle></PubmedArticleSet>'
            )
            pm_rel = "06_refs/cache/verify_efetch_pubmed_test_20260101T000000Z.xml"
            pm_path = proj / pm_rel
            pm_path.write_bytes(pm_xml)
            pm_parsed = refproof.parse_pubmed_payload(pm_xml)["33445566"]
            pm_parsed["cache_file"] = pm_rel
            pm_parsed["cache_sha256"] = refproof.file_sha256(pm_path)
            pm_parsed["fresh_fetch"] = True

            # 2) Crossref foundational methodology DOI fixture (Benjamini & Hochberg 1995)
            cr_json = json.dumps({
                "status": "ok",
                "message": {
                    "DOI": "10.1111/j.2517-6161.1995.tb02031.x",
                    "title": ["Controlling the False Discovery Rate: A Practical and Powerful Approach to Multiple Testing"],
                    "container-title": ["Journal of the Royal Statistical Society Series B"],
                    "issued": {"date-parts": [[1995]]},
                    "author": [
                        {"family": "Benjamini", "given": "Yoav"},
                        {"family": "Hochberg", "given": " Yosef"},
                    ],
                    "type": "journal-article",
                },
            }).encode("utf-8")
            cr_rel = "06_refs/cache/verify_crossref_bh1995_20260101T000000Z.json"
            cr_path = proj / cr_rel
            cr_path.write_bytes(cr_json)
            cr_parsed = refproof.parse_crossref_payload(cr_json)
            cr_parsed["cache_file"] = cr_rel
            cr_parsed["cache_sha256"] = refproof.file_sha256(cr_path)
            cr_parsed["fresh_fetch"] = True

            # 3) Real R citation record if Rscript is available
            with mock.patch.dict(os.environ, {"MEDPAPER_PROJECT": str(proj)}):
                r_rec = eu.r_citation_record("survival", fresh=True, purpose="verify")

            taken: set[str] = set()
            e_pm = bl._entry_from_record({**pm_parsed, "source": "pubmed"}, taken)
            e_cr = bl._entry_from_record({**cr_parsed, "source": "crossref", "authority_kind": "methodology_doi"}, taken)
            e_au = bl._entry_from_record(r_rec, taken)

            entries = [e_pm, e_cr, e_au]
            lib_path = proj / "06_refs/library.json"
            lib_path.write_text(json.dumps({"entries": entries}, indent=2, ensure_ascii=False), encoding="utf-8")

            entries_sorted = sorted(entries, key=lambda x: x["citekey"])
            (proj / "06_refs/refs.bib").write_text(bl.to_bibtex(entries_sorted), encoding="utf-8")
            (proj / "06_refs/refs.ris").write_text(bl.to_ris(entries_sorted), encoding="utf-8")

            r_pm = vf.verify_entry(e_pm, pm_parsed, False, project=proj)
            r_cr = vf.verify_entry(e_cr, cr_parsed, False, project=proj)
            r_au = vf.verify_entry(e_au, r_rec, False, project=proj)
            self.assertTrue(r_pm["verified"] and r_cr["verified"] and r_au["verified"])

            verified_doc = {
                "schema": refproof.SCHEMA,
                "generator": {
                    "tool": refproof.GENERATOR,
                    "mode": "fresh_multi_authority_verify",
                    "source": "NCBI PubMed EFetch + Crossref/Authority",
                },
                "verified_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "strict": False,
                "library_sha256": refproof.file_sha256(lib_path),
                "n_entries": 3,
                "n_verified": 3,
                "records": {
                    e_pm["citekey"]: r_pm,
                    e_cr["citekey"]: r_cr,
                    e_au["citekey"]: r_au,
                },
            }
            (proj / "06_refs/verified.json").write_text(json.dumps(verified_doc, indent=2), encoding="utf-8")

            ok, problems, cnt = refproof.validate_local_proof(proj)
            self.assertTrue(ok, msg=f"validate_local_proof failed: {problems}")
            self.assertEqual(cnt, 3)

            ctx_bib = Ctx(pipe, st, proj, pipe.stage("S13_reflib"), {"check": "bib_ris_match_library"})
            res_bib = get("bib_ris_match_library")(ctx_bib)
            self.assertTrue(res_bib.ok, msg=res_bib.detail)

            ctx_lib = Ctx(pipe, st, proj, pipe.stage("S13_reflib"), {"check": "refs_library", "min_entries": 3})
            res_lib = get("refs_library")(ctx_lib)
            self.assertTrue(res_lib.ok, msg=res_lib.detail)

            with mock.patch("pubmed.eutils.efetch", return_value=[pm_parsed]), \
                 mock.patch("pubmed.eutils.crossref_fetch", return_value=cr_parsed), \
                 mock.patch("pubmed.eutils.r_citation_record", return_value=r_rec):
                ctx_live = Ctx(pipe, st, proj, pipe.stage("S13_reflib"), {"check": "reference_provenance", "live": True})
                res_live = get("reference_provenance")(ctx_live)
                self.assertTrue(res_live.ok, msg=res_live.detail)

            # Negative check: tampering Crossref year in library.json even after updating library_sha256 must fail
            entries[1]["year"] = "1999"
            lib_path.write_text(json.dumps({"entries": entries}, indent=2, ensure_ascii=False), encoding="utf-8")
            verified_doc["library_sha256"] = refproof.file_sha256(lib_path)
            (proj / "06_refs/verified.json").write_text(json.dumps(verified_doc, indent=2), encoding="utf-8")
            ok_tampered, probs_tampered, _ = refproof.validate_local_proof(proj)
            self.assertFalse(ok_tampered)
            self.assertTrue(any("year differs from Crossref payload" in p for p in probs_tampered))

    def test_02_genre_aware_quotas_and_candidate_pool_archival(self) -> None:
        print("[2/6] Testing article_genre Brief_Report quotas & candidate-pool archival...", flush=True)
        from wfcore import registry
        from wfcore.checks import Ctx, get, load_all
        from wfcore.state import State

        load_all()
        pipe = registry.load()

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "project"
            (proj / "01_protocol").mkdir(parents=True)
            (proj / "06_refs").mkdir(parents=True)
            (proj / "07_manuscript").mkdir(parents=True)
            st = State(proj, ".wf").create("medpaper", pipe.meta["version"], "S07_artifacts")

            cur_year = datetime.now(timezone.utc).year
            bench = {
                "comparators": [
                    {"citekey": f"comp{i}", "year": cur_year - 1, "observations": {"main_figures": 2, "figure_types": "forest + survival"}}
                    for i in range(1, 4)
                ],
                "adaptation": {"displays": {"figure_count_rationale": "Concise brief report matching 3 recent pharmacovigilance brief communications."}},
            }
            plan = {
                "main_figures": [{"id": "Figure 1"}],
                "main_tables": [{"id": "Table 1"}],
            }
            (proj / "01_protocol/artifact_benchmark.json").write_text(json.dumps(bench), encoding="utf-8")
            (proj / "01_protocol/artifact_plan.json").write_text(json.dumps(plan), encoding="utf-8")

            # Default Original_Article must reject 3 comparators & 1 figure
            ctx_orig = Ctx(pipe, st, proj, pipe.stage("S07_artifacts"), {"check": "benchmark_display_sufficiency"})
            self.assertFalse(get("benchmark_display_sufficiency")(ctx_orig).ok)

            # Brief_Report without rationale must also be rejected
            (proj / "01_protocol/analysis_contract.json").write_text(
                json.dumps({"article_genre": "Brief_Report"}), encoding="utf-8"
            )
            self.assertFalse(get("benchmark_display_sufficiency")(ctx_orig).ok)

            # Brief_Report with substantive rationale passes with 3 comparators and 1 figure + 1 table
            (proj / "01_protocol/analysis_contract.json").write_text(
                json.dumps({
                    "article_genre": "Brief_Report",
                    "genre_rationale": "Focused rare safety-signal evaluation with compact cohort size suited to a Brief Report format.",
                }),
                encoding="utf-8",
            )
            res_brief = get("benchmark_display_sufficiency")(ctx_orig)
            self.assertTrue(res_brief.ok, msg=res_brief.detail)

            # Literature sufficiency & candidate archival
            entries = [{"citekey": f"ref{i}", "year": str(cur_year - 1)} for i in range(15)]
            entries[14]["pool_role"] = "candidate"
            (proj / "06_refs/library.json").write_text(json.dumps({"entries": entries}), encoding="utf-8")
            ctx_lib = Ctx(pipe, st, proj, pipe.stage("S13_reflib"), {"check": "literature_sufficiency", "mode": "library"})
            self.assertTrue(get("literature_sufficiency")(ctx_lib).ok)

            # Cite ref0..ref9 in introduction/discussion; ref10..ref13 uncited without reason -> fail first
            (proj / "07_manuscript/introduction.md").write_text(" ".join(f"[@ref{i}]" for i in range(4)), encoding="utf-8")
            (proj / "07_manuscript/discussion.md").write_text(" ".join(f"[@ref{i}]" for i in range(4, 10)), encoding="utf-8")
            ctx_usage = Ctx(pipe, st, proj, pipe.stage("S17_assemble"), {"check": "reference_usage"})
            self.assertFalse(get("reference_usage")(ctx_usage).ok)

            # Run build_library.py --archive-uncited and recheck
            env = {**os.environ, "MEDPAPER_PROJECT": str(proj), "MEDPAPER_ROOT": str(ROOT)}
            proc = subprocess.run(
                [sys.executable, str(ROOT / "tools/pubmed/build_library.py"), "--archive-uncited"],
                capture_output=True, text=True, env=env, check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue(get("reference_usage")(ctx_usage).ok)

    def test_03_clinical_units_proportions_and_measure_families(self) -> None:
        print("[3/6] Testing clinical unit scrub, statistical percentage modes & MEASURE_FAMILIES...", flush=True)
        from wfcore import claims, proportions
        from wfcore.checks.numbers import _offenders

        # Standard clinical units/stagings do not trigger false unprovenanced-number errors
        prose = (
            "Baseline eGFR < 60 mL/min/1.73 m² (or 1.73 m2), tumor stage cT2N0M0, ECOG status 0-1, "
            "NYHA class II-III, CHA2DS2-VASc score, and 1-, 3-, and 5-year survival were assessed."
        )
        offenders = _offenders(prose, {60.0}, {"60"}, set())
        self.assertEqual(offenders, [], msg=f"Unexpected offenders: {offenders}")
        # Genuine unbacked clinical value still flagged
        self.assertTrue(_offenders("Median biomarker level was 87.4 ng/mL.", {60.0}, {"60"}, set()))

        # Statistical proportion modes: weighted_survey, survival_km, cif, pooled_mi
        catalog = {
            "f_svy": {
                "values": {"pct_w": 14.23, "n_unw": 142, "N_unw": 1150},
                "context": {"percentage_kind": "weighted_survey", "percentage_basis": "NHANES MEC survey-weighted adults"},
            },
            "f_km": {
                "values": {"km_3y": 78.41, "n_at_risk_0": 420},
                "context": {"percentage_kind": "survival_km", "percentage_basis": "Kaplan-Meier 3-year OS estimate"},
            },
            "f_mi": {
                "values": {"mi_pct": 23.6, "N_total": 500, "m_imputations": 20},
                "context": {"percentage_kind": "pooled_mi", "percentage_basis": "Rubin pooled across 20 MICE imputations"},
            },
        }
        claim_ok = {
            "fact_ids": ["f_svy", "f_km", "f_mi"],
            "different_percentage_bases": "survey-weighted prevalence, KM survival, and MI pooled proportion",
            "proportions": [
                {"fact_id": "f_svy", "reported": "14.2%", "percentage_key": "pct_w", "unweighted_n_key": "n_unw", "denominator_key": "N_unw"},
                {"fact_id": "f_km", "reported": "78.4%", "percentage_key": "km_3y", "at_risk_key": "n_at_risk_0"},
                {"fact_id": "f_mi", "reported": "23.6%", "percentage_key": "mi_pct", "denominator_key": "N_total"},
            ],
        }
        clause = "Estimates were 14.2%, 78.4%, and 23.6% (survey-weighted prevalence, KM survival, and MI pooled proportion)."
        self.assertEqual(proportions.validate(claim_ok, catalog, clause), [])

        # Wrong percentage must fail
        claim_bad = json.loads(json.dumps(claim_ok))
        claim_bad["proportions"][0]["reported"] = "19.2%"
        self.assertTrue(proportions.validate(claim_bad, catalog, clause.replace("14.2%", "19.2%")))

        # Expanded MEASURE_FAMILIES
        for fam in ("regression_slope", "rmst_difference", "geometric_mean_ratio",
                    "predictive_value", "reclassification", "heterogeneity_i2", "mendelian_randomization_ivw"):
            self.assertIn(fam, claims.MEASURE_FAMILIES)

    def test_04_threeline_to_wordtables_lossless_inheritance(self) -> None:
        print("[4/6] Testing threeline.py (.xlsx) -> wordtables.py (.docx) style inheritance...", flush=True)
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from tables.threeline import write_table
        from wfcore import wordtables

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            xlsx_rel = "04_tables/main/table1_baseline.xlsx"
            write_table(
                proj / xlsx_rel,
                sheet="Table 1",
                title="Table 1. Baseline characteristics by treatment exposure.",
                header=["Characteristic", "Exposed (n = 120)", "Unexposed (n = 240)", "P value"],
                rows=[
                    ["Age group, n (%)", "", "", ""],
                    ["< 65 years", "70 (58.3)", "160 (66.7)", "0.042"],
                    [">= 65 years", "50 (41.7)", "80 (33.3)", ""],
                ],
                footnotes=["Abbreviations: n, number of patients."],
                group_rows=[0],
                indent_rows=[1, 2],
                align=["left", "center", "center", "right"],
                col_widths=[36.0, 14.0, 14.0, 10.0],
            )
            doc = Document()
            style = {
                "paper_size": "LETTER",
                "margins_in": 1.0,
                "body_font_pt": 10.0,
                "font_name": "Times New Roman",
                "line_spacing": 1.15,
            }
            wordtables.append_tables(
                doc,
                proj,
                [{"id": "Table 1", "file": xlsx_rel, "sheet": "Table 1", "caption": "Table 1. Baseline characteristics."}],
                style,
            )
            self.assertEqual(wordtables.table_problems(doc), [])
            tbl = doc.tables[0]
            # Column 0 width weight (36.0) > Column 3 width weight (10.0)
            self.assertGreater(tbl.columns[0].width, tbl.columns[3].width)
            # Group row (row index 1 in table: row 0 is header) preserves bold
            self.assertTrue(all(r.bold for r in tbl.cell(1, 0).paragraphs[0].runs))
            # Indented sub-row (row index 2) preserves paragraph left_indent without leading spaces in text
            self.assertEqual(tbl.cell(2, 0).text, "<\u00a065 years")
            self.assertFalse(tbl.cell(2, 0).text.startswith(" "))
            self.assertIsNotNone(tbl.cell(2, 0).paragraphs[0].paragraph_format.left_indent)
            self.assertGreater(tbl.cell(2, 0).paragraphs[0].paragraph_format.left_indent, 0)
            # Right-aligned P value column preserved on data row
            self.assertEqual(tbl.cell(2, 3).paragraphs[0].alignment, WD_ALIGN_PARAGRAPH.RIGHT)

    def test_05_reproduce_float_rtol_and_loop_preserve_unaffected(self) -> None:
        print("[5/6] Testing reproduce.py bounded float_rtol & wf loop --preserve-unaffected...", flush=True)
        from analysis import reproduce as rp
        from wfcore import cli, registry
        from wfcore.state import State

        base = {"n_events": 42, "hr": 1.8500000000001, "environment": {"writer": "medpaper-results-v1", "float_rtol": 1e-12}}
        near = {"n_events": 42, "hr": 1.8500000000002, "environment": {"writer": "medpaper-results-v1", "float_rtol": 1e-12}}
        count_diff = {"n_events": 43, "hr": 1.8500000000001, "environment": {"writer": "medpaper-results-v1", "float_rtol": 1e-12}}
        excessive_tol = {"n_events": 42, "hr": 1.85, "environment": {"writer": "medpaper-results-v1", "float_rtol": 1e-5}}

        self.assertTrue(rp.canonical_equal(near, base))
        self.assertFalse(rp.canonical_equal(count_diff, base))
        with self.assertRaises(ValueError):
            rp.canonical_equal(near, excessive_tol)

        pipe = registry.load()
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "project"
            proj.mkdir(parents=True)
            st = State(proj, ".wf").create("medpaper", pipe.meta["version"], "S10_tables")
            st.record_decision("tables_visually_confirmed", "YES", "All rendered table PNG previews inspected with zero clipping.")
            st.complete("S10_tables", "S11_figures")
            st.clear_decisions_for(["S10_tables", "S11_figures"], preserve_names={"tables_visually_confirmed"})
            self.assertIsNotNone(st.decision("tables_visually_confirmed"))
            st.clear_decisions_for(["S10_tables", "S11_figures"])
            self.assertIsNone(st.decision("tables_visually_confirmed"))
            _ = cli

    def test_06_r_recipes_clinical_forest_consort_km_and_subtitle_gate(self) -> None:
        print("[6/6] Testing real R rendering of medpaper_clinical_forest, consort_flow, km_survival & QC gates...", flush=True)
        if not shutil.which("Rscript"):
            self.skipTest("Rscript not installed")
        from figures import qc, render_r
        from wfcore import displaylabels

        # Verify displaylabels catches Model 1a and bare Group 2, while allowing Stage 2 / Type 2
        self.assertIsNotNone(displaylabels.NUMBERED_MODEL_RE.search("Model 1a"))
        issues_bad = displaylabels.diagnose_label_token(
            "Group 2", path="04_tables/main/t.xlsx", locator="A4", surface="stub"
        )
        self.assertEqual([i["kind"] for i in issues_bad], ["raw_coding_label"])
        issues_ok = displaylabels.diagnose_label_token(
            "Stage 2 tumor with Type 2 diabetes (Grade 3)", path="04_tables/main/t.xlsx", locator="A5", surface="stub"
        )
        self.assertEqual(issues_ok, [])

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "project"
            (proj / "01_protocol").mkdir(parents=True)
            (proj / "03_analysis/results").mkdir(parents=True)
            (proj / "05_figures/out").mkdir(parents=True)
            (proj / "05_figures/qc").mkdir(parents=True)
            (proj / "07_manuscript").mkdir(parents=True)
            (proj / ".wf").mkdir(parents=True)
            (proj / ".wf/state.json").write_text(
                json.dumps({"pipeline_version": "1.32.0", "engine_pin": "1.32.0", "current": "S11_figures"}),
                encoding="utf-8",
            )

            res_payload = {
                "flow": {"db_a": 600, "db_b": 400, "merged": 1000, "excluded": 180, "analytic": 820},
                "forest": {"hr_yes": 1.65, "lo_yes": 1.18, "hi_yes": 2.31, "p_int": 0.038},
                "km": {"n0_a": 410, "n0_b": 410},
            }
            (proj / "03_analysis/results/v132.json").write_text(json.dumps(res_payload), encoding="utf-8")

            # Figure 1: multi-source orthogonal CONSORT flow with detail exclusions
            (proj / "05_figures/out/fig1_flow.R").write_text(
                'source(file.path(Sys.getenv("MEDPAPER_ROOT"), "tools/figures/r_style.R"))\n'
                'source(file.path(Sys.getenv("MEDPAPER_ROOT"), "tools/figures/r_recipes.R"))\n'
                'r <- medpaper_result("03_analysis/results/v132.json")\n'
                'nodes <- data.frame(\n'
                '  id = c("a", "b", "m", "ex", "fin"),\n'
                '  label = c("Registry cohort A", "Registry cohort B", "Combined screened records", "Excluded records", "Primary analytic cohort"),\n'
                '  n = c(600, 400, 1000, 180, 820),\n'
                '  x = c(0.26, 0.74, 0.50, 0.92, 0.50),\n'
                '  y = c(0.90, 0.90, 0.62, 0.36, 0.14),\n'
                '  detail = c("", "", "", "Age < 18 years (n = 100)\\nMissing follow-up (n = 80)", ""),\n'
                '  stringsAsFactors = FALSE\n'
                ')\n'
                'edges <- data.frame(from = c("a", "b", "m", "m"), to = c("m", "m", "ex", "fin"), stringsAsFactors = FALSE)\n'
                'p <- medpaper_consort_flow(nodes, edges, box_width = 0.34, box_height = 0.14, orthogonal = TRUE)\n'
                'medpaper_save(p, "05_figures/out/fig1_flow", width = "double", height_mm = 105)\n',
                encoding="utf-8",
            )

            # Figure 2: multi-column subgroup forest with duplicate Yes/No, Reference, NE, left count col & P for interaction
            (proj / "05_figures/out/fig2_forest.R").write_text(
                'source(file.path(Sys.getenv("MEDPAPER_ROOT"), "tools/figures/r_style.R"))\n'
                'source(file.path(Sys.getenv("MEDPAPER_ROOT"), "tools/figures/r_recipes.R"))\n'
                'df <- data.frame(\n'
                '  label = c("Exposure group", "Unexposed", "Exposed", "Prior hypertension", "Yes", "No", "Rare stratum"),\n'
                '  events_n = c("", "24/240", "38/180", "", "30/190", "32/230", "0/12"),\n'
                '  estimate = c(NA, NA, 1.65, NA, 1.82, 1.44, NA),\n'
                '  lower = c(NA, NA, 1.18, NA, 1.21, 0.96, NA),\n'
                '  upper = c(NA, NA, 2.31, NA, 2.74, 2.16, NA),\n'
                '  status = c("", "Reference", "", "", "", "", "NE"),\n'
                '  p_int = c("", "", "", "0.38", "", "", ""),\n'
                '  is_group = c(TRUE, FALSE, FALSE, TRUE, FALSE, FALSE, FALSE),\n'
                '  indent = c(FALSE, TRUE, TRUE, FALSE, TRUE, TRUE, TRUE),\n'
                '  stringsAsFactors = FALSE\n'
                ')\n'
                'res <- medpaper_clinical_forest(\n'
                '  df, measure = "Adjusted hazard ratio", null = 1, log_scale = TRUE,\n'
                '  left_cols = "events_n", left_headers = "Events/N",\n'
                '  p_interaction_col = "p_int", p_interaction_header = "P interaction"\n'
                ')\n'
                'medpaper_save(res$plot, "05_figures/out/fig2_forest", width = "double", height_mm = 88, panels = res$panels)\n',
                encoding="utf-8",
            )

            # Figure 3: KM survival + aligned risk table
            (proj / "05_figures/out/fig3_km.R").write_text(
                'source(file.path(Sys.getenv("MEDPAPER_ROOT"), "tools/figures/r_style.R"))\n'
                'source(file.path(Sys.getenv("MEDPAPER_ROOT"), "tools/figures/r_recipes.R"))\n'
                'curve_df <- data.frame(\n'
                '  time = c(0, 12, 24, 36, 0, 12, 24, 36),\n'
                '  surv = c(1.00, 0.92, 0.85, 0.79, 1.00, 0.86, 0.74, 0.66),\n'
                '  group = rep(c("Standard therapy", "Intensive therapy"), each = 4),\n'
                '  stringsAsFactors = FALSE\n'
                ')\n'
                'censor_df <- data.frame(\n'
                '  time = c(18, 30), surv = c(0.88, 0.70),\n'
                '  group = c("Standard therapy", "Intensive therapy"), stringsAsFactors = FALSE\n'
                ')\n'
                'risk_df <- data.frame(\n'
                '  time = rep(c(0, 12, 24, 36), 2),\n'
                '  n_risk = c(410, 380, 342, 298, 410, 355, 304, 251),\n'
                '  group = rep(c("Standard therapy", "Intensive therapy"), each = 4),\n'
                '  stringsAsFactors = FALSE\n'
                ')\n'
                'km <- medpaper_km_survival(curve_df, risk_df, censor_data = censor_df, x_label = "Months since index date", p_label = "Log-rank P = 0.012")\n'
                'medpaper_save(km$plot, "05_figures/out/fig3_km", width = "double", height_mm = 115, panels = km$panels)\n',
                encoding="utf-8",
            )

            plan = {
                "main_figures": [
                    {
                        "id": "Figure 1",
                        "renderer": "R",
                        "archetype": "flow_diagram",
                        "width": "double",
                        "script": "05_figures/out/fig1_flow.R",
                        "file": "05_figures/out/fig1_flow.png",
                        "pdf": "05_figures/out/fig1_flow.pdf",
                        "source_results": ["03_analysis/results/v132.json"],
                    },
                    {
                        "id": "Figure 2",
                        "renderer": "R",
                        "archetype": "forest_plot",
                        "width": "double",
                        "script": "05_figures/out/fig2_forest.R",
                        "file": "05_figures/out/fig2_forest.png",
                        "pdf": "05_figures/out/fig2_forest.pdf",
                        "source_results": ["03_analysis/results/v132.json"],
                    },
                    {
                        "id": "Figure 3",
                        "renderer": "R",
                        "archetype": "km_survival",
                        "width": "double",
                        "script": "05_figures/out/fig3_km.R",
                        "file": "05_figures/out/fig3_km.png",
                        "pdf": "05_figures/out/fig3_km.pdf",
                        "source_results": ["03_analysis/results/v132.json"],
                    },
                ],
                "supp_figures": [],
            }
            (proj / "01_protocol/artifact_plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
            (proj / "07_manuscript/claim_bindings.json").write_text(
                json.dumps({"schema_version": 2, "facts": [], "prose_claims": [], "table_claims": [], "figure_annotations": []}),
                encoding="utf-8",
            )

            for fid in ("Figure 1", "Figure 2", "Figure 3"):
                render_r.render(proj, fid)

            arch = qc.load_archetypes()
            # Avoid numeric figure_annotation binding check on pure visual structural check by testing structural/QC checks
            for idx, fid in enumerate(("Figure 1", "Figure 2", "Figure 3")):
                rep = qc._qc_figure(plan["main_figures"][idx], {}, arch, proj)
                structural_failures = [
                    c for c in rep["checks"]
                    if not c["ok"] and c["severity"] == "fail" and c["name"] != "figure_annotation_provenance"
                ]
                self.assertEqual(structural_failures, [], msg=f"{fid} failed QC: {structural_failures}")

            # Verify no_figure_subtitle blocks any injected subtitle metadata
            sidecar_p = proj / "05_figures/qc/fig2_forest.artist.json"
            art_doc = json.loads(sidecar_p.read_text(encoding="utf-8"))
            art_doc["subtitles_found"] = ["Multivariable Cox model adjusted for age"]
            sidecar_p.write_text(json.dumps(art_doc), encoding="utf-8")
            rep_sub = qc._qc_figure(plan["main_figures"][1], {}, arch, proj)
            sub_chk = next(c for c in rep_sub["checks"] if c["name"] == "no_figure_subtitle")
            self.assertFalse(sub_chk["ok"])

    def test_07_s20_journal_display_fit_and_pristine_workspace_no_deadlock(self) -> None:
        print("[7/8] Testing S20/S22 journal_display_fit & journal_workspace_ready deadlock resolution...", flush=True)
        from wfcore import journalworkspace, registry
        from wfcore.checks import Ctx, get, load_all
        from wfcore.packagefreeze import _sha256
        from wfcore.state import State

        load_all()
        pipe = registry.load()

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "project"
            for d in ("01_protocol", "04_tables", "05_figures", "07_manuscript", "08_submission/integration"):
                (proj / d).mkdir(parents=True)
            st = State(proj, ".wf").create("medpaper", pipe.meta["version"], "S20_journal")

            sci_plan = {
                "main_figures": [{"id": f"Figure {i}"} for i in range(1, 6)],
                "main_tables": [{"id": f"Table {i}"} for i in range(1, 4)],
                "supp_figures": [{"id": "Figure S1"}],
                "supp_tables": [{"id": "Table S1"}],
            }
            (proj / "01_protocol/artifact_plan.json").write_text(json.dumps(sci_plan, indent=2), encoding="utf-8")
            (proj / "08_submission/integration/artifact_plan.json").write_text(json.dumps(sci_plan, indent=2), encoding="utf-8")
            (proj / "07_manuscript/full_manuscript.md").write_text("# Abstract\n\nFrozen science.\n", encoding="utf-8")
            (proj / "08_submission/integration/full_manuscript.md").write_text("# Abstract\n\nFrozen science.\n", encoding="utf-8")

            freeze_files = [
                {"path": "01_protocol/artifact_plan.json", "sha256": journalworkspace._sha256(proj / "01_protocol/artifact_plan.json")},
                {"path": "07_manuscript/full_manuscript.md", "sha256": journalworkspace._sha256(proj / "07_manuscript/full_manuscript.md")},
            ]
            ws_manifest = {
                "schema_version": 1,
                "scientific_freeze_id": "freeze-1",
                "journal": "Clinical Research Journal",
                "issn": "1234-5678",
                "files": [
                    {
                        "source": "01_protocol/artifact_plan.json",
                        "source_sha256": freeze_files[0]["sha256"],
                        "destination": "08_submission/integration/artifact_plan.json",
                        "initial_destination_sha256": freeze_files[0]["sha256"],
                    },
                    {
                        "source": "07_manuscript/full_manuscript.md",
                        "source_sha256": freeze_files[1]["sha256"],
                        "destination": "08_submission/integration/full_manuscript.md",
                        "initial_destination_sha256": freeze_files[1]["sha256"],
                    },
                ],
            }
            (proj / "08_submission/target_journal.json").write_text(
                json.dumps({"journal": "Clinical Research Journal", "issn": "1234-5678"}), encoding="utf-8"
            )
            (proj / "08_submission/integration/journal_workspace.json").write_text(
                json.dumps(ws_manifest, indent=2), encoding="utf-8"
            )
            (proj / "08_submission/submission_requirements.json").write_text(
                json.dumps({
                    "article_type": "Research",
                    "display_limits": {
                        "main_display_items": {
                            "status": "required",
                            "value": 6,
                            "source": "https://journal.example/guidelines",
                            "article_type": "Research",
                        }
                    },
                }),
                encoding="utf-8",
            )

            ctx_s20 = Ctx(pipe, st, proj, pipe.stage("S20_journal"), {"check": "journal_display_fit"})
            ctx_s22 = Ctx(pipe, st, proj, pipe.stage("S22_polish"), {"check": "journal_display_fit"})

            with mock.patch("wfcore.journalworkspace.verify_scientific_freeze", return_value=(True, [], {"freeze_id": "freeze-1", "files": freeze_files})), \
                 mock.patch("wfcore.journalcontext.enabled", return_value=False):
                # Route A: integration/artifact_plan.json kept pristine at S20 -> both S20 gates pass; S22 blocks until adapted
                self.assertTrue(journalworkspace.verify(proj, require_pristine=True)[0])
                self.assertTrue(get("journal_display_fit")(ctx_s20).ok)
                self.assertFalse(get("journal_display_fit")(ctx_s22).ok)

                # Route B: integration/artifact_plan.json adapted at S20 (<= 6 main displays + reason) -> both S20 and S22 pass!
                adapted_plan = {
                    "main_figures": [{"id": f"Figure {i}"} for i in range(1, 4)],
                    "main_tables": [{"id": f"Table {i}"} for i in range(1, 4)],
                    "supp_figures": [{"id": "Figure S1"}, {"id": "Figure S2"}, {"id": "Figure S3"}],
                    "supp_tables": [{"id": "Table S1"}],
                    "journal_adaptation_reason": "Retained 3 core figures and 3 tables (6 total) in main text and moved 2 sensitivity figures to supplement per journal 6-item cap.",
                }
                (proj / "08_submission/integration/artifact_plan.json").write_text(
                    json.dumps(adapted_plan, indent=2), encoding="utf-8"
                )
                self.assertTrue(journalworkspace.verify(proj, require_pristine=True)[0])
                self.assertTrue(get("journal_display_fit")(ctx_s20).ok)
                self.assertTrue(get("journal_display_fit")(ctx_s22).ok)

                # Mutating prose full_manuscript.md before S20 closes is still strictly rejected by require_pristine=True
                (proj / "08_submission/integration/full_manuscript.md").write_text("# Abstract\n\nPremature edit.\n", encoding="utf-8")
                self.assertFalse(journalworkspace.verify(proj, require_pristine=True)[0])

    def test_08_s22_subpanel_renumbering_abbreviation_glossary_and_inline_image_facts(self) -> None:
        print("[8/8] Testing S22 subpanel renumbering, abbreviation glossary stripping & lint_abbreviations...", flush=True)
        from text import polish
        from wfcore import presentation

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "project"
            snap = proj / "08_submission/integration/prepolish"
            snap.mkdir(parents=True)

            before_main = (
                "# Abstract\n\n"
                "Systemic tyrosine kinase inhibitors (TKIs) and immune checkpoint inhibitors (ICIs) were evaluated "
                "across 120 patients (P = 0.004) [@smith2024trial].\n\n"
                "# Introduction\n\n"
                "Prior TKI studies evaluated PD-1, PD-L1, CTLA-4, and LAG-3 pathways under BH-FDR control (Figure 1A, Figure 40).\n\n"
                "# Results\n\n"
                "Sensitivity analyses held across strata (Figure 4A, Figure 4B; HR 1.85, 95% CI 1.22 to 2.81). "
                "Latency was consistent (Figure 5B; median 77.0 days).\n\n"
                "# Declarations and Statements\n\n"
                "## Abbreviations\n\n"
                "BH-FDR, Benjamini-Hochberg false discovery rate; CI, confidence interval; "
                "CTLA-4, cytotoxic T-lymphocyte-associated protein 4; ICI, immune checkpoint inhibitor; "
                "LAG-3, lymphocyte-activation gene 3; PD-1, programmed cell death protein 1; "
                "PD-L1, programmed death-ligand 1; TKI, tyrosine kinase inhibitor; 95% CI, 95% confidence interval.\n"
            )
            before_supp = "# Supplementary Methods\n\nAdditional protocol details.\n"
            before_stmt = (
                "# Declarations and Statements\n\n"
                "## Funding\n\nNone.\n\n"
                "## Abbreviations\n\n"
                "CTLA-4, cytotoxic T-lymphocyte-associated protein 4; LAG-3, lymphocyte-activation gene 3; "
                "PD-1, programmed cell death protein 1; PD-L1, programmed death-ligand 1; 95% CI, 95% confidence interval.\n"
            )

            rel_main = "08_submission/integration/full_manuscript.md"
            rel_supp = "08_submission/integration/supplementary_methods.md"
            rel_stmt = "08_submission/integration/statements.md"

            (snap / "full_manuscript.md").write_text(before_main, encoding="utf-8")
            (snap / "supplementary_methods.md").write_text(before_supp, encoding="utf-8")
            (snap / "statements.md").write_text(before_stmt, encoding="utf-8")

            moved_orig = "Sensitivity analyses held across strata (Figure 4A, Figure 4B; HR 1.85, 95% CI 1.22 to 2.81)."
            moved_after = "Sensitivity analyses held across strata (Figure S3a, Figure S3b; HR 1.85, 95% CI 1.22 to 2.81)."

            after_main = (
                "# Abstract\n\n"
                "Systemic tyrosine kinase inhibitors (TKIs) and immune checkpoint inhibitors (ICIs) were evaluated "
                "across 120 patients (P = 0.004) [@smith2024trial].\n\n"
                "# Introduction\n\n"
                "Prior TKI studies evaluated PD-1, PD-L1, CTLA-4, and LAG-3 pathways under Benjamini-Hochberg false discovery rate (BH-FDR) control (Figure 1a, Figure 40).\n\n"
                "![Figure 1](05_figures/out/Figure1.png){width=6.0in}\n\n"
                "# Results\n\n"
                "Latency was consistent (Figure S4b; median 77.0 days) under BH-FDR thresholds.\n\n"
                "# Declarations and Statements\n\n"
                "## Funding\n\nNone.\n"
            )
            after_supp = before_supp + "\n" + moved_after + "\n"
            after_stmt = "# Declarations and Statements\n\n## Funding\n\nNone.\n"

            (proj / rel_main).write_text(after_main, encoding="utf-8")
            (proj / rel_supp).write_text(after_supp, encoding="utf-8")
            (proj / rel_stmt).write_text(after_stmt, encoding="utf-8")

            index = {
                "snapshot_id": "snap-v132",
                "files": {
                    rel_main: polish.facts(before_main),
                    rel_supp: polish.facts(before_supp),
                    rel_stmt: polish.facts(before_stmt),
                },
            }
            (proj / presentation.MAP).write_text(
                json.dumps({
                    "snapshot_id": "snap-v132",
                    "renumbering": {"Figure 4": "Figure S3", "Figure 5": "Figure S4"},
                    "moves": [{"from": rel_main, "to": rel_supp, "text": moved_orig, "after": moved_after}],
                }),
                encoding="utf-8",
            )

            problems = presentation.check(proj, snap, index, polish.facts)
            self.assertEqual(problems, [], msg=f"Unexpected presentation problems: {problems}")

            docs = [(rel_main, after_main), (rel_supp, after_supp), (rel_stmt, after_stmt)]
            abbr_issues = [x for x in polish.lint_abbreviations(docs) if x["severity"] == "blocking"]
            self.assertEqual(abbr_issues, [], msg=f"Unexpected blocking abbreviation issues: {abbr_issues}")

    def test_09_s23_embedded_figures_preserved_and_wide_inline_tables_landscape_wrapped(self) -> None:
        print("[9/9] Testing S23 apply_docx <w:drawing> preservation, orphan media audit & wide inline table landscape wrapping...", flush=True)
        import re
        import zipfile
        from xml.etree import ElementTree as ET
        from docx import Document
        from docx.enum.section import WD_ORIENT
        from docx.shared import Inches
        from manuscript.build_docx import normalize_docx
        from tables.threeline import write_table
        from wfcore import journalspec, submissionlayout, wordtables

        # Minimal valid 1x1 PNG bytes
        png_bytes = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
            b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "project"
            (proj / "04_tables/main").mkdir(parents=True)
            img_path = proj / "fig1.png"
            img_path.write_bytes(png_bytes)

            # Build 2 wide 8-column tables (landscape) and 1 narrow 3-column table (portrait)
            write_table(
                proj / "04_tables/main/t1.xlsx",
                sheet="Table 1",
                title="Table 1. Wide baseline characteristics.",
                header=["Characteristic", "Arm A", "Arm B", "Arm C", "Arm D", "Arm E", "Arm F", "P value"],
                rows=[["Age, mean (SD)", "61.2 (10.1)", "62.4 (9.8)", "60.8 (11.0)", "63.0 (9.5)", "59.9 (10.4)", "61.7 (10.0)", "0.41"]],
                footnotes=["See Table 2 for multivariable regression results."],
            )
            write_table(
                proj / "04_tables/main/t2.xlsx",
                sheet="Table 2",
                title="Table 2. Wide regression models.",
                header=["Model", "Events", "N", "Crude OR", "Adjusted OR", "95% CI Low", "95% CI High", "P value"],
                rows=[["Primary", "42", "500", "2.10", "1.85", "1.22", "2.81", "0.004"]],
                footnotes=["Abbreviations: CI, confidence interval; OR, odds ratio."],
            )
            write_table(
                proj / "04_tables/main/t3.xlsx",
                sheet="Table 3",
                title="Table 3. Compact summary.",
                header=["Subgroup", "Events", "P value"],
                rows=[["Overall", "42", "0.004"]],
                footnotes=["Abbreviations: P, probability value."],
            )

            doc = Document()
            doc.add_heading("Clinical Study Title", level=0)
            doc.add_heading("Results", level=1)
            p_fig = doc.add_paragraph("Tumor colour was analysed across centres (Table 1 and Table 2). ")
            p_fig.add_run().add_picture(str(img_path), width=Inches(1.5))
            doc.add_paragraph("Compact subgroup findings are summarized in Table 3.")
            doc.add_heading("References", level=1)
            doc.add_paragraph("1. Smith A. Clinical study. 2025.")

            style = {
                "font_family": "Times New Roman",
                "body_font_pt": 12,
                "title_font_pt": 14,
                "section_heading_font_pt": 12,
                "subsection_heading_font_pt": 12,
                "line_spacing": 2.0,
                "paragraph_spacing_after_pt": 0,
                "paper_size": "A4",
                "margins_in": 1.0,
                "all_text_black": True,
                "external_hyperlinks": False,
                "journal_profile": {"spelling": "american", "number_format": {}},
                "journal_project": str(proj),
            }
            entries = [
                {"id": "Table 1", "file": "04_tables/main/t1.xlsx", "sheet": "Table 1", "caption": "Table 1. Wide baseline characteristics."},
                {"id": "Table 2", "file": "04_tables/main/t2.xlsx", "sheet": "Table 2", "caption": "Table 2. Wide regression models."},
                {"id": "Table 3", "file": "04_tables/main/t3.xlsx", "sheet": "Table 3", "caption": "Table 3. Compact summary."},
            ]
            wordtables.embed_tables_in_text(doc, proj, entries, style)
            out_docx = proj / "manuscript.docx"
            doc.save(out_docx)

            # Run full normalize_docx (which invokes journalspec.apply_docx + section geometry normalization)
            normalize_docx(out_docx, style, "manuscript")

            # 1) Verify <w:drawing> and <a:blip> survived apply_docx + normalize_docx, while spelling updated
            with zipfile.ZipFile(out_docx) as zf:
                media = [n for n in zf.namelist() if n.startswith("word/media/")]
                xml_root = ET.fromstring(zf.read("word/document.xml"))
            drawings = [n for n in xml_root.iter() if n.tag.rsplit("}", 1)[-1] == "drawing"]
            blips = [n for n in xml_root.iter() if n.tag.rsplit("}", 1)[-1] == "blip"]
            self.assertEqual(len(media), 1)
            self.assertGreaterEqual(len(drawings), 1, msg="Embedded <w:drawing> was destroyed by apply_docx!")
            self.assertGreaterEqual(len(blips), 1, msg="Embedded <a:blip> was destroyed by apply_docx!")
            self.assertEqual(submissionlayout.docx_embedded_media_problems(out_docx, allow_embedded_figures=True), [])

            checked = Document(out_docx)
            full_txt = "\n".join(p.text for p in checked.paragraphs)
            self.assertIn("color", full_txt)
            self.assertIn("analyzed", full_txt)
            self.assertIn("centers", full_txt)

            # 2) Verify section orientations: Portrait (intro+fig) -> Landscape (Table 1) -> Landscape (Table 2) -> Portrait (Table 3 + Refs)
            orientations = [sec.orientation for sec in checked.sections]
            self.assertEqual(
                orientations,
                [WD_ORIENT.PORTRAIT, WD_ORIENT.LANDSCAPE, WD_ORIENT.LANDSCAPE, WD_ORIENT.PORTRAIT],
                msg=f"Unexpected section orientation sequence: {orientations}",
            )
            self.assertEqual(wordtables.table_problems(checked), [])

            # 3) Negative guard: stripped <w:drawing> with orphan word/media/ must be caught by docx_embedded_media_problems
            orphan_docx = proj / "orphan_media.docx"
            with zipfile.ZipFile(out_docx, "r") as zin, zipfile.ZipFile(orphan_docx, "w") as zout:
                for info in zin.infolist():
                    blob = zin.read(info.filename)
                    if info.filename == "word/document.xml":
                        blob = re.sub(rb"<w:drawing\b.*?</w:drawing>", b"", blob, flags=re.S)
                    zout.writestr(info, blob)
            orphan_probs = submissionlayout.docx_embedded_media_problems(orphan_docx, allow_embedded_figures=True)
            self.assertTrue(any("embedded figures were stripped" in p for p in orphan_probs), msg=orphan_probs)

    def test_10_embedded_table_footnotes_and_docx_section_word_counts(self):
        """Non-final table footnotes must survive section breaks; docx_sections & polish must exclude embedded display text and Impact statements."""
        from docx import Document
        from docx.enum.style import WD_STYLE_TYPE
        from docx.oxml.ns import qn
        from manuscript.build_docx import normalize_docx
        from tables.threeline import write_table
        from wfcore import submission, wordtables
        from wfcore.checks.polish import _canonical_section_counts

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            (proj / "04_tables/main").mkdir(parents=True)

            write_table(
                proj / "04_tables/main/t1.xlsx",
                sheet="Table 1",
                title="Table 1. Cohort characteristics.",
                header=["Group", "N", "Age", "Female", "BMI", "Stage", "Score", "P value"],
                rows=[["Exposed", "250", "61.0", "120", "24.1", "III", "1.40", "0.002"]],
                footnotes=[
                    "Table1NoteFirst: values are median and count.",
                    "Table1NoteLast: final footnote on non-final table must survive sectPr.",
                ],
            )
            write_table(
                proj / "04_tables/main/t2.xlsx",
                sheet="Table 2",
                title="Table 2. Multivariable regression.",
                header=["Model", "Events", "N", "Crude OR", "Adjusted OR", "CI Low", "CI High", "P value"],
                rows=[["Primary", "42", "500", "2.10", "1.85", "1.22", "2.81", "0.004"]],
                footnotes=["Table2NoteOnly: final footnote on last table."],
            )

            doc = Document()
            doc.styles.add_style("ImageCaption", WD_STYLE_TYPE.PARAGRAPH)
            doc.add_heading("Clinical Cohort Manuscript Title", level=0)
            doc.add_heading("Abstract", level=1)
            doc.add_heading("Background", level=2)
            doc.add_paragraph("Background abstract narrative sentence.")
            doc.add_heading("Methods", level=2)
            doc.add_paragraph("Structured abstract methods sentence.")
            doc.add_heading("Impact statements", level=2)
            doc.add_paragraph("ImpactStatementMarker clinical takeaway not counted in abstract.")
            doc.add_paragraph("Keywords: cohort; outcomes; safety")
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("Intro narrative sentence.")
            doc.add_heading("Methods", level=1)
            doc.add_paragraph("Full methods body sentence.")
            doc.add_heading("Results", level=1)
            doc.add_paragraph("Results narrative references Table 1 and Table 2 clearly.")
            doc.add_paragraph("Fig. 1 InlineFigureCaptionMarker showing survival curve.", style="ImageCaption")
            doc.add_heading("Discussion", level=1)
            doc.add_paragraph("Discussion body sentence.")
            doc.add_heading("References", level=1)
            doc.add_paragraph("1. Smith A. Clinical cohort study. 2025.")

            style = {
                "font_family": "Times New Roman",
                "body_font_pt": 12,
                "title_font_pt": 14,
                "section_heading_font_pt": 12,
                "subsection_heading_font_pt": 12,
                "line_spacing": 2.0,
                "paragraph_spacing_after_pt": 0,
                "paper_size": "A4",
                "margins_in": 1.0,
                "all_text_black": True,
                "external_hyperlinks": False,
                "journal_profile": {"spelling": "american", "number_format": {}},
                "journal_project": str(proj),
            }
            entries = [
                {"id": "Table 1", "file": "04_tables/main/t1.xlsx", "sheet": "Table 1", "caption": "Table 1. Cohort characteristics."},
                {"id": "Table 2", "file": "04_tables/main/t2.xlsx", "sheet": "Table 2", "caption": "Table 2. Multivariable regression."},
            ]
            wordtables.embed_tables_in_text(doc, proj, entries, style)
            out_docx = proj / "manuscript.docx"
            doc.save(out_docx)
            normalize_docx(out_docx, style, "manuscript")

            checked = Document(out_docx)
            all_para_text = "\n".join(p.text for p in checked.paragraphs)
            # 1) Non-final table's final footnote must survive sectPr stripping
            self.assertIn("Table1NoteFirst", all_para_text)
            self.assertIn("Table1NoteLast", all_para_text)
            self.assertIn("Table2NoteOnly", all_para_text)

            # 2) Bookmark names <= 40 chars and globally unique; bookmark IDs globally unique
            bm_nodes = list(checked.element.iter(qn("w:bookmarkStart")))
            bm_names = [n.get(qn("w:name")) for n in bm_nodes]
            bm_ids = [n.get(qn("w:id")) for n in bm_nodes]
            self.assertTrue(all(len(name) <= 40 for name in bm_names), msg=bm_names)
            self.assertEqual(len(bm_names), len(set(bm_names)), msg=bm_names)
            self.assertEqual(len(bm_ids), len(set(bm_ids)), msg=bm_ids)
            self.assertTrue(any(name.startswith("medpaper_tblnote_") for name in bm_names))

            # 3) docx_sections must exclude tables, table captions/footnotes, ImageCaption, and Impact statements
            title, sections, full_text = submission.docx_sections(out_docx)
            self.assertEqual(title, "Clinical Cohort Manuscript Title")
            self.assertIn("Structured abstract methods sentence.", sections["Abstract"])
            self.assertNotIn("ImpactStatementMarker", sections["Abstract"])
            self.assertIn("ImpactStatementMarker", sections.get("Impact statements", ""))
            self.assertIn("Full methods body sentence.", sections["Methods"])
            self.assertIn("Results narrative references Table 1 and Table 2 clearly.", sections["Results"])
            self.assertNotIn("Exposed", sections["Results"])
            self.assertNotIn("Table 1. Cohort characteristics.", sections["Results"])
            self.assertNotIn("Table1NoteLast", sections["Results"])
            self.assertNotIn("InlineFigureCaptionMarker", sections["Results"])
            # all_visible (full_text) still contains complete visible document text
            self.assertIn("Exposed", full_text)
            self.assertIn("Table1NoteLast", full_text)
            self.assertIn("InlineFigureCaptionMarker", full_text)
            self.assertIn("ImpactStatementMarker", full_text)

            # 4) Markdown _canonical_section_counts aligns with DOCX exclusion of Impact statements and inline figure lines
            md = (
                "# Abstract\n\n"
                "## Background\n\nAlpha beta gamma.\n\n"
                "## Impact statements\n\nExcluded impact words here.\n\n"
                "Keywords: alpha; beta\n\n"
                "# Results\n\n"
                "Delta epsilon.\n\n"
                "![Fig. 1 Inline caption words excluded.](05_figures/out/Figure1.png){width=6.0in}\n\n"
                "# Conclusion\n\nZeta eta.\n"
            )
            md_counts = _canonical_section_counts(md)
            self.assertEqual(md_counts["abstract"], 4)  # Background + Alpha beta gamma
            self.assertEqual(md_counts["results"], 2)   # Delta epsilon
            self.assertEqual(md_counts["conclusion"], 2)  # Zeta eta

    def test_11_s24_presentationdelta_and_cross_checker_compatibility(self):
        """S24 derived 08_submission/ presentation deltas route through meaning review while frozen science stays hard-blocked."""
        from openpyxl import load_workbook
        from tables.threeline import write_table
        from text import polish as text_polish
        from wfcore import discussion, presentationdelta as delta, revision
        from wfcore.checks.numbers import NUM_RE, _scrub
        from wfcore.checks.refs import citekeys
        from wfcore.packagefreeze import _sha256

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            for d in (
                "03_analysis/results",
                "04_tables/supplementary",
                "06_refs/cache",
                "07_manuscript",
                "08_submission/bundle",
                "08_submission/integration",
                ".wf",
            ):
                (proj / d).mkdir(parents=True, exist_ok=True)

            # Frozen scientific pool in 03_analysis/results and 07_manuscript
            (proj / "03_analysis/results/summary.json").write_text(
                json.dumps({"total": 500, "overlap": 68, "window_days": 90, "sub_n": 120, "or": 1.85}),
                encoding="utf-8",
            )
            (proj / "06_refs/refs.bib").write_text(
                "@article{smith2024,\n  author={Smith, A.},\n  year={2024}\n}\n",
                encoding="utf-8",
            )
            (proj / "07_manuscript/results.md").write_text(
                "Frozen master results: 500 patients (68 overlap; within 90 days; OR 1.85) [@smith2024].\n",
                encoding="utf-8",
            )

            supp_src = proj / "04_tables/supplementary/Supplementary_Tables.xlsx"
            write_table(
                supp_src,
                sheet="Table S1",
                title="Table S1. Sensitivity analysis.",
                header=["Model", "N", "OR"],
                rows=[["S1", "500", "1.85"]],
                footnotes=["See Figure 4B for details."],
            )
            supp_bundle = proj / "08_submission/bundle/Supplemental_File_2_Supplementary_Tables.xlsx"
            shutil.copy2(supp_src, supp_bundle)

            dup_block = (
                "## Extended statistical protocol\n\n"
                "We evaluated 500 patients using multivariable logistic regression adjusted for age and baseline risk score."
            )
            supp_md = proj / "08_submission/integration/supplementary_methods.md"
            supp_md.write_text(
                f"# Supplementary Methods\n\nContact: author@example.org\n\n{dup_block}\n\n## Intermediate note\n\nBrief intermediate paragraph.\n\n{dup_block}\n",
                encoding="utf-8",
            )
            full_md = proj / "08_submission/integration/full_manuscript.md"
            full_md.write_text(
                "# Abstract\n\nEvents occurred early in 500 patients [@smith2024].\n\n"
                "# Results\n\nPrimary OR was 1.85 in 500 patients [@smith2024].\n",
                encoding="utf-8",
            )

            base = revision.snapshot(proj)
            pres_base = delta.snapshot(proj, base)
            rev = {
                "schema_version": 2,
                "round_id": "R005",
                "status": "active",
                "review_stage": "S24_package_human_review",
                "presentation_candidate": True,
                "baseline": base,
                "presentation_baseline": pres_base,
            }

            # 1) Runtime gate cache in 06_refs/cache/ must be ignored as renewable evidence
            (proj / "06_refs/cache/gate_efetch_pubmed_1.xml").write_text("<PubmedArticleSet/>", encoding="utf-8")
            self.assertEqual(delta.classify(proj, rev)["class"], "presentation")

            # 2) Modifying derived 08_submission/bundle/*.xlsx (adding cover sheet + updating footnote ref)
            #    and derived 08_submission/integration/*.md (deduplicating non-adjacent block, restoring
            #    Abbreviations, expanding S1–S8 / Online Resources 1–3, clarifying grounded numbers 68 & 90 days)
            wb = load_workbook(supp_bundle)
            cover = wb.create_sheet("Online Resource 2", 0)
            cover["A1"] = "Online Resource 2. Supplementary Tables (author@example.org)"
            wb["Table S1"]["A4"] = "See Figure S3b for details."
            wb.save(supp_bundle)
            wb.close()

            supp_md.write_text(
                f"# Supplementary Methods (Online Resource 1)\n\nContact: author@example.org\n\n{dup_block}\n\n## Intermediate note\n\nBrief intermediate paragraph.\n",
                encoding="utf-8",
            )
            full_md.write_text(
                "# Abstract\n\nEvents occurred predominantly within 90 days in 500 patients [@smith2024].\n\n"
                "# Results\n\nPrimary OR was 1.85 in 500 patients (including 68 overlap cases; sensitivity models S1–S8 in Online Resources 1–3) [@smith2024].\n\n"
                "# Declarations and Statements\n\n## Abbreviations\n\nOR, odds ratio; PD-1, programmed cell death protein 1; v29.1, dictionary version 29.1.\n",
                encoding="utf-8",
            )

            res_uncertain = delta.classify(proj, rev)
            self.assertEqual(res_uncertain["class"], "needs_executor_meaning_review", msg=res_uncertain)

            # Attach 5-part meaning_review -> resolves to 'presentation'
            uncertain_files = res_uncertain["needs_review"]
            rev["meaning_review"] = {
                "verdict": "UNCHANGED_SCIENCE",
                "files": {r: _sha256(proj / r) for r in uncertain_files},
                "baseline": {r: pres_base[r]["sha256"] for r in uncertain_files},
                "population_comparison": "Same 500-patient cohort and 68 overlap subset already frozen in S19 results.",
                "endpoints_time_units": "Clarified 'early' as 'predominantly within 90 days' from frozen S19 summary.",
                "direction_negation_uncertainty": "Direction, OR 1.85 magnitude, and uncertainty intervals are identical to S19.",
                "methods_claims": "Removed duplicate paragraph and added Online Resources 1-3 and S1-S8 labels only.",
                "rendered_displays": "Added cover sheet to derived bundle Excel and updated Figure 4B -> Figure S3b footnote.",
            }
            res_ok = delta.classify(proj, rev)
            self.assertEqual(res_ok["class"], "presentation", msg=res_ok)

            # 3) Negative guard A: fabricating an ungrounded number (9999) in 08_submission/ must still be 'scientific'
            saved_md = full_md.read_text(encoding="utf-8")
            full_md.write_text(
                saved_md.replace("# Results\n\n", "# Results\n\nFabricated subgroup of 9999 patients. "),
                encoding="utf-8",
            )
            self.assertEqual(delta.classify(proj, rev)["class"], "scientific")
            full_md.write_text(saved_md, encoding="utf-8")

            # 4) Negative guard B: touching frozen 04_tables/*.xlsx must still be hard-blocked as 'scientific'
            wb_frozen = load_workbook(supp_src)
            wb_frozen["Table S1"]["C3"] = "2.99"
            wb_frozen.save(supp_src)
            wb_frozen.close()
            self.assertEqual(delta.classify(proj, rev)["class"], "scientific")

            # 5) Cross-checker compatibility: email not mistaken for citekey, bracket abbrev & inline image bold,
            #    MedDRA (SMQ) code scrubbing, and bilingual Discussion audit
            self.assertEqual(citekeys("Corresponding email: author@example.org; citation [@smith2024]."), ["smith2024"])
            scrubbed_tokens = NUM_RE.findall(
                _scrub("Standardized MedDRA Query (SMQ) 20000107 and Preferred Term [PT] 10012345 across S1–S8 in Online Resources 1–3 showed 42 events.")
            )
            self.assertEqual(scrubbed_tokens, ["42"])

            sample_full = (
                "# Abstract\n\nAdverse event (AE) rate was assessed. AE was frequent. AE remained stable.\n\n"
                "# Introduction\n\nStandardized query [SQ] and adverse event (AE) were used. SQ and AE were tracked. SQ and AE were validated.\n\n"
                "![**Fig. 1** Survival curve for AE.](05_figures/out/Figure1.png){width=6.0in}\n\n"
                "# Declarations and Statements\n\n## Abbreviations\n\nAE, adverse event; ROR, reporting odds ratio.\n\n"
                "# Figure legends\n\nFigure 1. Adverse event (AE) and reporting odds ratio (ROR) curves.\n"
            )
            self.assertEqual(text_polish.lint_abbreviations([("08_submission/integration/full_manuscript.md", sample_full)]), [])
            struct_issues = text_polish.lint_structure("08_submission/integration/full_manuscript.md", sample_full)
            self.assertFalse(any(x["kind"] == "inline_bold" for x in struct_issues), msg=struct_issues)

            zh_report = (
                "## Reader comprehension\n\n段落结构清晰，读者容易理解研究人群与结局指标的对应关系，逻辑严密且无歧义表述。\n\n"
                "## Discussion audit\n\n"
                "1. 结果复述核查：讨论部分未机械复述或照搬结果章节的数值；"
                "2. 与既往文献对比及差异原因：详细比较了同类前期研究并分析了人群异质性导致的差异原因；"
                "3. 候选机制：阐述了心肌微循环障碍相关的病理生理与生物学通路机制；"
                "4. 临床实践意义：明确指出了高危患者的早期监测与临床决策指导价值。\n"
            )
            self.assertEqual(discussion.audit_report_discussion_problems(zh_report, "review.md"), [])

    def test_12_section_balance_baselines_and_required_main_sections(self):
        """S07/S14/S22 section-balance baselines, comparator citation parity, and S20-S23 required_main_sections H1 enforcement."""
        from docx import Document
        from manuscript.build_docx import normalize_docx
        from wfcore import benchmark, guidelinerules, journalspec, registry, submission
        from wfcore.checks import Ctx, get, load_all
        from wfcore.state import State

        load_all()
        pipe = registry.load()

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            for d in ("01_protocol", "06_refs", "07_manuscript", "08_submission/integration", "08_submission/bundle", ".wf"):
                (proj / d).mkdir(parents=True, exist_ok=True)
            (proj / "01_protocol/artifact_plan.json").write_text(json.dumps({"main_figures": [], "main_tables": []}), encoding="utf-8")
            state = State(proj).create("medpaper", "1.32.0", "S14_introduction")

            # 1) extract_section_words & comparator_section_baselines
            sample_article = (
                "Abstract\nShort summary.\n\n"
                "Introduction\n" + ("clinical background sentence " * 200) + "\n\n"
                "Methods\n" + ("cohort selection criteria " * 250) + "\n\n"
                "Results\n" + ("primary outcome estimate " * 300) + "\n\n"
                "Discussion\n" + ("interpretation clinical meaning " * 220) + "\n\n"
                "References\n1. Author A. 2024.\n"
            )
            extracted = benchmark.extract_section_words(sample_article)
            self.assertGreaterEqual(extracted.get("introduction", 0), 500)
            self.assertGreaterEqual(extracted.get("methods", 0), 600)
            self.assertGreaterEqual(extracted.get("results", 0), 700)
            self.assertGreaterEqual(extracted.get("discussion", 0), 500)

            bench_doc = {
                "benchmark_version": 1,
                "comparators": [
                    {"citekey": "comp1", "observations": {"citations": {"introduction": 22}, "section_words": {"introduction": 760, "methods": 900, "results": 1400, "discussion": 950}}},
                    {"citekey": "comp2", "observations": {"citations": {"introduction": 26}, "section_words": {"introduction": 840, "methods": 850, "results": 1300, "discussion": 900}}},
                ],
            }
            (proj / "01_protocol/artifact_benchmark.md").write_text(
                f"# Benchmark\n\n```json\n{json.dumps(bench_doc)}\n```\n",
                encoding="utf-8",
            )
            base_summary = benchmark.comparator_section_baselines(proj, "science")
            self.assertEqual(base_summary["sections"]["introduction"]["median"], 800)
            self.assertEqual(base_summary["intro_citations_median"], 24)

            # 2) S14 section_balance_health warns on thin Original Article Intro (<400 words & <50% of 800)
            intro_path = proj / "07_manuscript/introduction.md"
            intro_path.write_text("# Introduction\n\n" + ("clinical background word " * 80) + "\n", encoding="utf-8")
            r_thin = get("section_balance_health")(
                Ctx(pipe, state, proj, pipe.stage("S14_introduction"), {"mode": "intro", "path": "07_manuscript/introduction.md", "since": "1.32.0"})
            )
            self.assertFalse(r_thin.ok)
            self.assertEqual(r_thin.severity, "warn")
            self.assertIn("under 50%", r_thin.detail)

            # Expanded Introduction passes
            intro_path.write_text("# Introduction\n\n" + ("clinical background word " * 160) + "\n", encoding="utf-8")
            r_ok = get("section_balance_health")(
                Ctx(pipe, state, proj, pipe.stage("S14_introduction"), {"mode": "intro", "path": "07_manuscript/introduction.md", "since": "1.32.0"})
            )
            self.assertTrue(r_ok.ok, msg=r_ok.detail)

            # Brief_Report adapts intro floor to 200 words (no false warning on 220-word intro when no comparator median blocks it)
            (proj / "01_protocol/idea.json").write_text(
                json.dumps({"article_genre": "Brief_Report", "genre_rationale": "Focused clinical pharmacovigilance series well suited for a concise brief report format."}),
                encoding="utf-8",
            )
            (proj / "01_protocol/artifact_benchmark.md").unlink()
            intro_path.write_text("# Introduction\n\n" + ("concise clinical word " * 75) + "\n", encoding="utf-8")
            r_brief = get("section_balance_health")(
                Ctx(pipe, state, proj, pipe.stage("S14_introduction"), {"mode": "intro", "path": "07_manuscript/introduction.md", "since": "1.32.0"})
            )
            self.assertTrue(r_brief.ok, msg=r_brief.detail)
            (proj / "01_protocol/idea.json").unlink()
            (proj / "01_protocol/artifact_benchmark.md").write_text(
                f"# Benchmark\n\n```json\n{json.dumps(bench_doc)}\n```\n",
                encoding="utf-8",
            )

            # 3) literature_sufficiency warns when S14 meets static 10-ref floor (12 refs) but lags high comparator median (24)
            lib_entries = [{"citekey": f"ref{i}", "year": 2024} for i in range(1, 30)]
            (proj / "06_refs/library.json").write_text(json.dumps({"entries": lib_entries}), encoding="utf-8")
            intro_path.write_text(
                "# Introduction\n\n" + " ".join(f"Background claim [@ref{i}]." for i in range(1, 13)) + "\n",
                encoding="utf-8",
            )
            r_lit = get("literature_sufficiency")(
                Ctx(pipe, state, proj, pipe.stage("S14_introduction"), {"mode": "section", "path": "07_manuscript/introduction.md", "since": "1.30.0"})
            )
            self.assertFalse(r_lit.ok)
            self.assertEqual(r_lit.severity, "warn")
            self.assertIn("comparator Introduction citation median", r_lit.detail)

            # 4) S22 section_balance_health warns on <10% Intro share and >30% shrinkage vs S19 scientific master
            sci_full = (
                "# Clinical Cohort Study Title For Testing\n\n"
                "# Abstract\n\nConcise summary.\n\nKeywords: cohort, safety, outcomes\n\n"
                "# Introduction\n\n" + ("background narrative word " * 160) + "\n\n"
                "# Methods\n\n" + ("methodological detail word " * 300) + "\n\n"
                "# Results\n\n" + ("clinical result word " * 400) + "\n\n"
                "# Discussion\n\n" + ("clinical discussion word " * 300) + "\n\n"
                "# References\n\n::: {#refs}\n:::\n\n# Figure legends\n\nFigure 1. Curve.\n"
            )
            (proj / "07_manuscript/full_manuscript.md").write_text(sci_full, encoding="utf-8")
            trimmed_full = sci_full.replace("background narrative word " * 160, "background narrative word " * 60)
            (proj / "08_submission/integration/full_manuscript.md").write_text(trimmed_full, encoding="utf-8")
            r_shrink = get("section_balance_health")(
                Ctx(pipe, state, proj, pipe.stage("S22_polish"), {"mode": "full", "layer": "journal", "path": "08_submission/integration/full_manuscript.md", "since": "1.32.0"})
            )
            self.assertFalse(r_shrink.ok)
            self.assertEqual(r_shrink.severity, "warn")
            self.assertIn("shrank by", r_shrink.detail)
            self.assertIn("< 10%", r_shrink.detail)

            # 5) required_main_sections H1 verification (Markdown + DOCX + guidelinerules)
            req_list = ["Introduction", "Aim", "Method", "Ethics approval", "Results", "Discussion", "Conclusion", "Declarations", "References"]
            (proj / "08_submission/submission_requirements.json").write_text(
                json.dumps({
                    "article_type": "Original Research",
                    "required_main_sections": req_list,
                    "display_placement": {
                        "figures": "embedded_in_text",
                        "tables": "embedded_in_text",
                        "source": "https://example.org/guide",
                        "quote": "Embed figures and tables in text.",
                    },
                }),
                encoding="utf-8",
            )
            (proj / "08_submission/target_journal.json").write_text(json.dumps({"journal": "Synthetic Clinical Journal"}), encoding="utf-8")
            self.assertEqual(guidelinerules.config_value(proj, {"type": "profile", "field": "required_main_sections"}), req_list)

            # Demoted ## Aim and ## Ethics approval + plural # Methods must fail manuscript_structure
            demoted_md = (
                "# Clinical Cohort Study Title For Testing\n\n"
                "# Abstract\n\nSummary text.\n\nKeywords: cohort, safety, outcomes\n\n"
                "# Introduction\n\nBackground text.\n\n## Aim\n\nObjective text.\n\n"
                "# Methods\n\nMethod text.\n\n## Ethics approval\n\nWaived.\n\n"
                "# Results\n\nResult text.\n\n# Discussion\n\nDiscussion text.\n\n"
                "# Conclusion\n\nConclusion text.\n\n# Declarations\n\nNone.\n\n"
                "# References\n\n::: {#refs}\n:::\n"
            )
            (proj / "08_submission/integration/full_manuscript.md").write_text(demoted_md, encoding="utf-8")
            r_demoted = get("manuscript_structure")(
                Ctx(pipe, state, proj, pipe.stage("S22_polish"), {"path": "08_submission/integration/full_manuscript.md"})
            )
            self.assertFalse(r_demoted.ok)
            self.assertIn("demoted to a subheading", r_demoted.detail)
            self.assertIn("singular/plural", r_demoted.detail)

            # Exact H1 alignment passes manuscript_structure & DOCX journalspec.docx_problems
            aligned_md = (
                "# Clinical Cohort Study Title For Testing\n\n"
                "# Abstract\n\nSummary text.\n\nKeywords: cohort, safety, outcomes\n\n"
                "# Introduction\n\nBackground text.\n\n# Aim\n\nObjective text.\n\n"
                "# Method\n\nMethod text.\n\n# Ethics approval\n\nWaived.\n\n"
                "# Results\n\nResult text.\n\n# Discussion\n\nDiscussion text.\n\n"
                "# Conclusion\n\nConclusion text.\n\n# Declarations\n\nNone.\n\n"
                "# References\n\n::: {#refs}\n:::\n"
            )
            (proj / "08_submission/integration/full_manuscript.md").write_text(aligned_md, encoding="utf-8")
            r_aligned = get("manuscript_structure")(
                Ctx(pipe, state, proj, pipe.stage("S22_polish"), {"path": "08_submission/integration/full_manuscript.md"})
            )
            self.assertTrue(r_aligned.ok, msg=r_aligned.detail)

            # DOCX verification: demoted H2 vs aligned H1
            style = {
                "font_family": "Times New Roman", "body_font_pt": 12, "title_font_pt": 14,
                "section_heading_font_pt": 12, "subsection_heading_font_pt": 12,
                "line_spacing": 2.0, "paragraph_spacing_after_pt": 0, "paper_size": "A4",
                "margins_in": 1.0, "all_text_black": True, "external_hyperlinks": False,
                "journal_profile": {}, "journal_project": str(proj),
            }
            bad_docx = proj / "08_submission/bundle/bad.docx"
            d_bad = Document()
            d_bad.add_heading("Clinical Cohort Study Title For Testing", level=0)
            d_bad.add_heading("Introduction", level=1); d_bad.add_paragraph("Background.")
            d_bad.add_heading("Aim", level=2); d_bad.add_paragraph("Objective.")
            d_bad.add_heading("Methods", level=1); d_bad.add_paragraph("Method.")
            d_bad.add_heading("Ethics approval", level=2); d_bad.add_paragraph("Waived.")
            for sec in ("Results", "Discussion", "Conclusion", "Declarations", "References"):
                d_bad.add_heading(sec, level=1); d_bad.add_paragraph("Body.")
            d_bad.save(bad_docx)
            normalize_docx(bad_docx, style, "manuscript")
            bad_probs = journalspec.docx_problems(bad_docx, {}, proj, "manuscript")
            self.assertTrue(any("demoted to a subheading" in p for p in bad_probs), msg=bad_probs)
            self.assertTrue(any("singular/plural" in p for p in bad_probs), msg=bad_probs)

            ok_docx = proj / "08_submission/bundle/ok.docx"
            d_ok = Document()
            d_ok.add_heading("Clinical Cohort Study Title For Testing", level=0)
            for sec in req_list:
                d_ok.add_heading(sec, level=1); d_ok.add_paragraph("Body text.")
            d_ok.save(ok_docx)
            normalize_docx(ok_docx, style, "manuscript")
            ok_probs = journalspec.docx_problems(ok_docx, {}, proj, "manuscript")
            self.assertEqual(ok_probs, [], msg=ok_probs)
            _, docx_secs, _ = submission.docx_sections(ok_docx)
            self.assertIn("Aim", docx_secs)
            self.assertIn("Ethics approval", docx_secs)
            self.assertIn("Methods", docx_secs)

    def test_13_runtime_speedup_and_anti_deadlock_tools(self) -> None:
        """Engine hash caching, PDF/table incremental skip, sync_claims --reanchor, polish --reanchor, rework --auto-changed, and --timings."""
        import time
        from openpyxl import Workbook
        from openpyxl.styles import Border, Side
        from pypdf import PdfWriter
        import rework as rework_mod
        from manuscript import sync_claims
        from tables import render_preview
        from text import polish as polish_mod
        from wfcore import benchmark, claims, cli, gatecache, gates, registry
        from wfcore.packagefreeze import _sha256
        from wfcore.state import State

        pipe = registry.load()

        # 1) Engine hash cache (zero _sha256 recomputation on warm hit + fast os.scandir + stat invalidation)
        gatecache.cached_engine_hashes(ROOT)
        t0 = time.perf_counter()
        with mock.patch("wfcore.gatecache._sha256", side_effect=AssertionError("expected warm stat cache hit")):
            warm_hashes = gatecache.cached_engine_hashes(ROOT)
        warm_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(warm_ms, 150.0, msg=f"warm cached_engine_hashes took {warm_ms:.2f} ms")
        warm_hashes["__mutated__"] = "bad"
        self.assertNotIn("__mutated__", gatecache.cached_engine_hashes(ROOT))

        with tempfile.TemporaryDirectory() as fake_repo_td:
            fake_repo = Path(fake_repo_td)
            (fake_repo / "tools").mkdir(parents=True)
            (fake_repo / "pipeline").mkdir(parents=True)
            sample_py = fake_repo / "tools/sample_mod.py"
            sample_py.write_text("VALUE = 1\n", encoding="utf-8")
            h1 = gatecache.cached_engine_hashes(fake_repo)["tools/sample_mod.py"]
            sample_py.write_text("VALUE = 222\n", encoding="utf-8")
            h2 = gatecache.cached_engine_hashes(fake_repo)["tools/sample_mod.py"]
            self.assertNotEqual(h1, h2)

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            for d in (
                "01_protocol",
                "03_analysis/results",
                "04_tables/main",
                "06_refs/fulltext",
                "06_refs/cache",
                "07_manuscript",
                ".wf/revisions",
            ):
                (proj / d).mkdir(parents=True, exist_ok=True)
            st = State(proj, ".wf").create("medpaper", "1.32.0", "S14_results")

            # 2) benchmark.text_of PDF disk cache hit in 06_refs/cache/
            pdf_path = proj / "06_refs/fulltext/comp_cohort.pdf"
            pw = PdfWriter()
            pw.add_blank_page(width=72, height=72)
            with pdf_path.open("wb") as fh:
                pw.write(fh)
            benchmark._FULLTEXT_MEM_CACHE.clear()
            _ = benchmark.text_of(pdf_path)
            cache_files = list((proj / "06_refs/cache").glob("fulltext_text_*.txt"))
            self.assertEqual(len(cache_files), 1)
            benchmark._FULLTEXT_MEM_CACHE.clear()
            with mock.patch("pypdf.PdfReader", side_effect=AssertionError("expected disk cache hit")):
                _ = benchmark.text_of(pdf_path)

            # 3) tables/render_preview.py --changed incremental skip
            from tables.threeline import write_table
            tbl_xlsx = proj / "04_tables/main/Table_1.xlsx"
            write_table(
                path=tbl_xlsx,
                sheet="Table 1",
                title="Table 1. Baseline characteristics of the synthetic cohort (N = 200).",
                header=["Characteristic", "Overall (N = 200)"],
                rows=[["Age, median (IQR), years", "64.0 (56.0–71.0)"]],
                footnotes=["Abbreviations: IQR, interquartile range."],
            )
            (proj / "01_protocol/artifact_plan.json").write_text(
                json.dumps({"main_tables": [{"id": "Table 1", "sheet": "Table 1", "file": "04_tables/main/Table_1.xlsx"}], "main_figures": []}),
                encoding="utf-8",
            )
            rep1 = render_preview.render_all(proj, engine="python", only_changed=True)
            self.assertTrue(rep1["tables"][0]["ok"])
            with mock.patch("tables.render_preview._render_python", side_effect=AssertionError("expected --changed skip")):
                rep2 = render_preview.render_all(proj, engine="python", only_changed=True)
            self.assertTrue(rep2["tables"][0]["ok"])

            # 4) manuscript/sync_claims.py --reanchor + tamper guard
            ctx_obj = {
                "outcome": "all-cause mortality",
                "population": "adult cohort",
                "comparison": "treatment group A vs group B",
                "model": "multivariable Cox model",
                "timepoint": "24-month follow-up",
                "unit": "hazard ratio",
                "denominator": "200 patients",
                "percentage_basis": "200 eligible adult patients followed for 24 months",
            }
            (proj / "03_analysis/results/main.json").write_text(
                json.dumps({
                    "primary_hr": {
                        "context": ctx_obj,
                        "values": {"events": 42, "n": 200, "pct": 21.0, "hr": 1.65, "ci_low": 1.12, "ci_high": 2.43, "p_value": 0.012, "followup_months": 24},
                    }
                }),
                encoding="utf-8",
            )
            (proj / "01_protocol/study_facts.json").write_text(
                json.dumps({"numeric_facts": {"f_hr": {"source": "03_analysis/results/main.json", "pointer": "/primary_hr", "context": ctx_obj}}}),
                encoding="utf-8",
            )
            orig_sent = (
                "In the randomised adult cohort comparing treatment group A vs group B over 24-month follow-up, "
                "all-cause mortality occurred in 42 of 200 patients (21.0%; multivariable Cox model hazard ratio 1.65, 95% CI 1.12–2.43, P = 0.012)."
            )
            edited_sent = (
                "Across the randomized adult cohort comparing treatment group A vs group B during 24-month follow-up, "
                "all-cause mortality occurred in 42 of 200 patients (21.0%; multivariable Cox model hazard ratio 1.65, 95% CI 1.12–2.43; P = 0.012)."
            )
            res_md = proj / "07_manuscript/results.md"
            res_md.write_text(f"# Results\n\n## Primary outcome\n\n{edited_sent}\n", encoding="utf-8")
            (proj / "07_manuscript/claim_bindings.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "claims": [{
                        "path": "07_manuscript/results.md",
                        "section": ["Primary outcome"],
                        "text": orig_sent,
                        "fact_ids": ["f_hr"],
                        "proportions": [{"fact_id": "f_hr", "numerator_key": "events", "denominator_key": "n", "reported": "21.0%"}],
                        "context_evidence": {
                            "f_hr": {
                                "fact_fingerprint": "stale_fp",
                                "claim_fingerprint": "stale_claim_fp",
                                "observations": {
                                    "population": "adult cohort",
                                    "comparison": "treatment group A vs group B",
                                    "model": "multivariable Cox model",
                                    "timepoint": "24-month follow-up",
                                    "unit": "hazard ratio",
                                },
                            }
                        },
                    }],
                }),
                encoding="utf-8",
            )
            self.assertNotEqual(claims.validate_prose(proj, "07_manuscript/results.md", res_md.read_text(encoding="utf-8")), [])
            rc_sync, sync_info = sync_claims.sync_bindings(proj, reanchor=True)
            self.assertEqual(rc_sync, 0, msg=sync_info)
            self.assertEqual(sync_info["claims_reanchored"], 1)
            self.assertEqual(claims.validate_prose(proj, "07_manuscript/results.md", res_md.read_text(encoding="utf-8")), [])

            # Negative guard: tampered numeric value must be rejected by sync_claims --reanchor
            tampered_sent = edited_sent.replace("1.65", "1.95")
            res_md.write_text(f"# Results\n\n## Primary outcome\n\n{tampered_sent}\n", encoding="utf-8")
            rc_bad, bad_info = sync_claims.sync_bindings(proj, reanchor=True)
            self.assertEqual(rc_bad, 2, msg=bad_info)
            res_md.write_text(f"# Results\n\n## Primary outcome\n\n{edited_sent}\n", encoding="utf-8")

            # 5) text/polish.py section --reanchor allows sourced additions and blocks unsourced numbers
            (proj / "06_refs/refs.bib").write_text("@article{adams2024,\n  title={Cohort study},\n  year={2024}\n}\n", encoding="utf-8")
            ns_snap = type("Args", (), {"file": "07_manuscript/results.md", "project": proj, "snapshot": True, "verify": False, "reanchor": False})()
            self.assertEqual(polish_mod.cmd_section(ns_snap), 0)

            # Fabricated number 9876 must fail --reanchor
            res_md.write_text(
                f"# Results\n\n## Primary outcome\n\n{edited_sent} Sensitivity analysis included 9876 events [@adams2024].\n",
                encoding="utf-8",
            )
            ns_reanchor_bad = type("Args", (), {"file": "07_manuscript/results.md", "project": proj, "snapshot": False, "verify": False, "reanchor": True})()
            self.assertEqual(polish_mod.cmd_section(ns_reanchor_bad), 2)

            # Grounded addition (24 months from main.json + valid citekey @adams2024) fails plain --verify but succeeds with --reanchor
            res_md.write_text(
                f"# Results\n\n## Primary outcome\n\n{edited_sent} Median follow-up duration remained 24 months [@adams2024].\n",
                encoding="utf-8",
            )
            ns_verify = type("Args", (), {"file": "07_manuscript/results.md", "project": proj, "snapshot": False, "verify": True, "reanchor": False})()
            self.assertEqual(polish_mod.cmd_section(ns_verify), 2)
            ns_reanchor_ok = type("Args", (), {"file": "07_manuscript/results.md", "project": proj, "snapshot": False, "verify": False, "reanchor": True})()
            self.assertEqual(polish_mod.cmd_section(ns_reanchor_ok), 0)

            # 6) rework.py mark --auto-changed + gates.run_stage timings & cache hit
            methods_md = proj / "07_manuscript/methods.md"
            methods_md.write_text("# Methods\n\nCohort methods text.\n", encoding="utf-8")
            base_snap = {
                "07_manuscript/results.md": "0" * 64,
                "07_manuscript/methods.md": _sha256(methods_md),
            }
            st.data["current"] = "S19_human_review"
            st.data["active_revision_round"] = "rev_001"
            st.save()
            rev_path = proj / ".wf/revisions/rev_001.json"
            rev_path.write_text(
                json.dumps({
                    "round_id": "rev_001",
                    "schema_version": 2,
                    "status": "active",
                    "review_stage": "S19_human_review",
                    "earliest_stage": "S14_results",
                    "allowed_files": ["07_manuscript/results.md", "07_manuscript/methods.md"],
                    "baseline": base_snap,
                    "items": [{
                        "id": "item_1",
                        "status": "open",
                        "kind": "results-prose",
                        "owning_stage": "S14_results",
                        "affected_sources": ["07_manuscript/results.md", "07_manuscript/methods.md"],
                        "request": "Clarify follow-up duration in Results.",
                        "acceptance_criteria": ["Follow-up stated"],
                    }],
                }),
                encoding="utf-8",
            )
            mark_args = type(
                "MarkArgs",
                (),
                {
                    "item": "item_1",
                    "summary": "Clarified 24-month follow-up in results.md and verified methods.md required no edits.",
                    "changed_file": [],
                    "checked_file": [],
                    "deleted_file": [],
                    "auto_changed": True,
                    "validated_by": ["wf check S14_results"],
                },
            )()
            self.assertEqual(rework_mod._cmd_mark(mark_args, proj, st), 0)
            saved_rev = json.loads(rev_path.read_text(encoding="utf-8"))
            self.assertEqual([x["path"] for x in saved_rev["items"][0]["changed_files"]], ["07_manuscript/results.md"])
            self.assertEqual([x["path"] for x in saved_rev["items"][0]["checked_files"]], ["07_manuscript/methods.md"])

            st.data.pop("active_revision_round", None)
            st.data["current"] = "S10_tables"
            st.save()
            t_run1: list[dict] = []
            _ = gates.run_stage(pipe, st, proj, pipe.stage("S10_tables"), reuse=True, record=True, break_on_blocker=False, timings=t_run1)
            t_run2: list[dict] = []
            _ = gates.run_stage(pipe, st, proj, pipe.stage("S10_tables"), reuse=True, record=True, break_on_blocker=False, timings=t_run2)
            self.assertTrue(len(t_run1) > 0)
            self.assertTrue(any(item["cached"] for item in t_run2), msg=t_run2)

    def test_14_lean_pipeline_reconcile_and_shorthand_context(self) -> None:
        """Auto S12 reconcile.py, clinical shorthand context matching, passage-free benchmark coverage, and lean pipeline.toml."""
        from manuscript import reconcile as reconcile_mod, sync_claims
        from wfcore import benchmark, claims, registry

        pipe = registry.load()
        # 1) Verify lean pipeline.toml invariants: no executor_acceptance on stages, no S20 journal_benchmark, live provenance only at S13/S19/S24
        for stg in pipe.stages:
            fns = [c.get("check") for c in stg.gate]
            self.assertNotIn("executor_acceptance", fns, msg=f"Unexpected executor_acceptance in {stg.id}")
        s20 = pipe.stage("S20_journal")
        self.assertNotIn("08_submission/integration/journal_benchmark.md", s20.outputs)
        live_stages = [
            stg.id
            for stg in pipe.stages
            for c in stg.gate
            if c.get("check") == "reference_provenance" and c.get("live") is True
        ]
        self.assertEqual(live_stages, ["S13_reflib", "S19_human_review", "S24_package_human_review"])
        self.assertFalse((ROOT / "pipeline/stages/S25_submission_audit.md").exists())
        self.assertTrue((ROOT / "reference/stage_details/S24_package_human_review.md").exists())

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            for d in ("01_protocol", "03_analysis/results", "04_tables/main", "05_figures/out", "07_manuscript", ".wf"):
                (proj / d).mkdir(parents=True, exist_ok=True)

            # 2) Clinical shorthand observation matches verbose exported context when polarity/adjustment/time align, while mismatched adjustment fails
            long_ctx = {
                "outcome": "all-cause mortality",
                "population": "eligible adult surgical cohort aged 18 years or older",
                "comparison": "early intervention arm versus standard care arm",
                "model": "multivariable Cox proportional hazards regression model adjusted for age, sex, and baseline stage",
                "timepoint": "24-month post-operative follow-up",
                "unit": "hazard ratio",
                "denominator": "200 patients",
            }
            (proj / "03_analysis/results/hr.json").write_text(
                json.dumps({"primary": {"context": long_ctx, "values": {"hr": 1.42, "ci_low": 1.05, "ci_high": 1.92, "p": 0.022}}}),
                encoding="utf-8",
            )
            (proj / "01_protocol/study_facts.json").write_text(
                json.dumps({"numeric_facts": {"f1": {"source": "03_analysis/results/hr.json", "pointer": "/primary", "context": long_ctx}}}),
                encoding="utf-8",
            )
            sent = (
                "In the eligible adult surgical cohort comparing early intervention arm vs standard care arm over 24-month follow-up, "
                "all-cause mortality yielded a multivariable Cox regression model hazard ratio of 1.42 (95% CI 1.05–1.92, P = 0.022; Table 1, Figure 1)."
            )
            res_md = proj / "07_manuscript/results.md"
            res_md.write_text(f"# Results\n\n{sent}\n", encoding="utf-8")

            shorthand_obs = {
                "population": "eligible adult surgical cohort",
                "comparison": "early intervention arm vs standard care arm",
                "model": "multivariable Cox regression model",
                "timepoint": "24-month follow-up",
                "unit": "hazard ratio",
            }
            (proj / "07_manuscript/claim_bindings.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "claims": [{
                        "path": "07_manuscript/results.md",
                        "section": ["Results"],
                        "text": sent,
                        "fact_ids": ["f1"],
                        "context_evidence": {
                            "f1": {"fact_fingerprint": "pending", "claim_fingerprint": "pending", "observations": shorthand_obs}
                        },
                    }],
                }),
                encoding="utf-8",
            )
            rc_sync, sync_info = sync_claims.sync_bindings(proj)
            self.assertEqual(rc_sync, 0, msg=sync_info)
            self.assertEqual(claims.validate_prose(proj, "07_manuscript/results.md", res_md.read_text(encoding="utf-8")), [])

            # Polarity mismatch ("unadjusted Cox regression model" vs multivariable adjusted fact) MUST fail
            bad_sent = sent.replace("multivariable Cox regression model", "unadjusted Cox regression model")
            res_md.write_text(f"# Results\n\n{bad_sent}\n", encoding="utf-8")
            bad_obs = dict(shorthand_obs, model="unadjusted Cox regression model")
            (proj / "07_manuscript/claim_bindings.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "claims": [{
                        "path": "07_manuscript/results.md",
                        "section": ["Results"],
                        "text": bad_sent,
                        "fact_ids": ["f1"],
                        "context_evidence": {
                            "f1": {"fact_fingerprint": "pending", "claim_fingerprint": "pending", "observations": bad_obs}
                        },
                    }],
                }),
                encoding="utf-8",
            )
            rc_bad, _ = sync_claims.sync_bindings(proj)
            self.assertNotEqual(rc_bad, 0)

            # 3) benchmark.coverage passes when target section cites declared citekeys without copying edited prose back into roles[].passage
            (proj / "06_refs").mkdir(parents=True, exist_ok=True)
            (proj / "06_refs/library.json").write_text(
                json.dumps({"entries": [{"citekey": "comp1"}, {"citekey": "comp2"}]}),
                encoding="utf-8",
            )
            (proj / "07_manuscript/introduction.md").write_text(
                "# Introduction\n\nPrior randomized clinical trials established baseline surgical morbidity across tertiary referral centers [@comp1; @comp2].\n",
                encoding="utf-8",
            )
            bench_payload = {
                "benchmark_version": 1,
                "adaptation": {
                    "references": {
                        "roles": [{"id": "r1", "section": "introduction", "required": True, "claim": "Baseline surgical morbidity", "citekeys": ["comp1", "comp2"]}]
                    }
                },
            }
            (proj / "01_protocol/artifact_benchmark.md").write_text(
                f"# Benchmark\n\n```json\n{json.dumps(bench_payload)}\n```\n",
                encoding="utf-8",
            )
            self.assertEqual(benchmark.coverage(proj, "introduction"), [])

            # 4) manuscript/reconcile.py generates 07_manuscript/reconciliation.md in one command
            from tables.threeline import write_table
            (proj / "06_refs").mkdir(parents=True, exist_ok=True)
            (proj / "07_manuscript/methods.md").write_text("# Methods\n\nStatistical methods are summarized in Table 1.\n", encoding="utf-8")
            write_table(
                proj / "04_tables/main/Table_1.xlsx",
                sheet="Table 1",
                title="Table 1. Primary Cox model.",
                header=["Outcome", "HR"],
                rows=[["All-cause mortality", "1.42"]],
                footnotes=["Abbreviations: HR, hazard ratio."],
            )
            (proj / "05_figures/out/Figure_1.pdf").write_bytes(b"%PDF-1.4\n%EOF\n")
            (proj / "05_figures/figure_legends.md").write_text("# Figure legends\n\nFigure 1. Survival curve.\n", encoding="utf-8")
            (proj / "01_protocol/artifact_plan.json").write_text(
                json.dumps({
                    "main_tables": [{"id": "Table 1", "sheet": "Table 1", "file": "04_tables/main/Table_1.xlsx"}],
                    "main_figures": [{"id": "Figure 1", "file": "05_figures/out/Figure_1.pdf"}],
                }),
                encoding="utf-8",
            )
            # Restore valid results.md & claim_bindings so numbers_cross_match / claims succeed
            res_md.write_text(f"# Results\n\n{sent}\n", encoding="utf-8")
            (proj / "07_manuscript/claim_bindings.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "claims": [{
                        "path": "07_manuscript/results.md",
                        "section": ["Results"],
                        "text": sent,
                        "fact_ids": ["f1"],
                        "context_evidence": {
                            "f1": {"fact_fingerprint": "pending", "claim_fingerprint": "pending", "observations": shorthand_obs}
                        },
                    }],
                }),
                encoding="utf-8",
            )
            self.assertEqual(sync_claims.sync_bindings(proj)[0], 0)
            rc_rec = reconcile_mod.main(["--project", str(proj)])
            rec_out = proj / "07_manuscript/reconciliation.md"
            self.assertEqual(rc_rec, 0, msg=rec_out.read_text(encoding="utf-8"))
            self.assertIn("file verified & cross-checked", rec_out.read_text(encoding="utf-8"))
            self.assertIn("Table 1", rec_out.read_text(encoding="utf-8"))
            self.assertIn("Figure 1", rec_out.read_text(encoding="utf-8"))

    def test_15_six_workflow_optimizations_end_to_end(self) -> None:
        """Test all 6 upgrades: R clinical_exports + fact bootstrap/claim scaffold, S15->S14 order & deepread roles, author preset/checklist, bundled CSLs, composite RCS/calibration, and clinical_lexicon.toml."""
        from manuscript import build_docx, sync_claims
        from tables.threeline import write_table
        from wfcore import authorblock, claims, registry
        from wfcore.checks import Ctx, get, load_all
        from wfcore.state import State

        load_all()
        pipe = registry.load()

        # 1) Verify S15_deepread precedes S14_introduction and S16_discussion
        sids = [s.id for s in pipe.stages]
        self.assertLess(sids.index("S13_reflib"), sids.index("S15_deepread"))
        self.assertLess(sids.index("S15_deepread"), sids.index("S14_introduction"))
        self.assertLess(sids.index("S14_introduction"), sids.index("S16_discussion"))

        # 2) Verify declarative clinical_lexicon.toml loaded 23+ families including specialty clinical metrics
        for fam in (
            "objective_response_rate",
            "vaccine_efficacy",
            "number_needed_to_treat",
            "longitudinal_slope",
            "win_ratio",
            "intraclass_correlation",
        ):
            self.assertIn(fam, claims.MEASURE_FAMILIES)
        self.assertIn("objective_response_rate", claims.measure_families("ORR was 42.5%"))
        self.assertIn("win_ratio", claims.measure_families("Primary composite WR 1.38"))
        self.assertIn("intraclass_correlation", claims.measure_families("Inter-reader ICC 0.91"))
        self.assertEqual(claims.measure_families("patients with stage II or stage III disease"), set())

        # 3) Verify all 8 bundled medical CSL styles resolve and compile cleanly via pandoc --citeproc
        expected_csls = {
            "vancouver.csl",
            "vancouver-brackets.csl",
            "vancouver-superscript.csl",
            "ama.csl",
            "nature.csl",
            "thelancet.csl",
            "elsevier-vancouver.csl",
            "apa.csl",
        }
        actual_csls = {p.name for p in (ROOT / "reference/csl").glob("*.csl")}
        self.assertTrue(expected_csls.issubset(actual_csls), msg=actual_csls)
        self.assertEqual(build_docx.resolve_csl_path("jama").name, "ama.csl")
        self.assertEqual(build_docx.resolve_csl_path("springer").name, "vancouver-brackets.csl")

        pandoc_bin = shutil.which("pandoc")
        if pandoc_bin:
            with tempfile.TemporaryDirectory() as csl_td:
                ctd = Path(csl_td)
                bib = ctd / "t.bib"
                bib.write_text(
                    "@article{smith2025,\n  author={Smith, John A. and Doe, Jane B.},\n  title={Clinical trial outcome},\n  journal={J Clin Med},\n  year={2025},\n  volume={12},\n  number={3},\n  pages={101-109},\n  doi={10.1000/jcm.2025.1}\n}\n",
                    encoding="utf-8",
                )
                md = ctd / "t.md"
                md.write_text("Prior evidence confirmed efficacy [@smith2025].\n\n# References\n", encoding="utf-8")
                for csl_name in sorted(expected_csls):
                    csl_file = build_docx.resolve_csl_path(csl_name)
                    res_p = subprocess.run(
                        [pandoc_bin, str(md), "--citeproc", "--bibliography", str(bib), "--csl", str(csl_file), "-t", "plain"],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(res_p.returncode, 0, msg=f"CSL {csl_name} failed pandoc: {res_p.stderr}")
                    self.assertIn("Smith", res_p.stdout)

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            for d in (
                "00_input",
                "01_protocol",
                "03_analysis/results",
                "04_tables/main",
                "06_refs/deepread",
                "07_manuscript",
                ".wf",
            ):
                (proj / d).mkdir(parents=True, exist_ok=True)
            st = State(proj, ".wf").create("medpaper", "1.32.0", "S09_results")

            # 4) Verify S15/S16 deepread_cited role scoping (introduction vs discussion)
            (proj / "06_refs/deepread/deepread_index.json").write_text(
                json.dumps({
                    "selected": [
                        {"citekey": "intro_mech2024", "role": "introduction"},
                        {"citekey": "disc_comp2025", "role": "discussion"},
                    ]
                }),
                encoding="utf-8",
            )
            (proj / "07_manuscript/introduction.md").write_text("# Introduction\n\nMechanism established [@intro_mech2024].\n", encoding="utf-8")
            (proj / "07_manuscript/discussion.md").write_text("# Discussion\n\nCompared with prior cohort [@disc_comp2025].\n", encoding="utf-8")
            self.assertTrue(
                get("deepread_cited")(Ctx(pipe, st, proj, pipe.stage("S16_discussion"), {"path": "07_manuscript/discussion.md"})).ok
            )
            self.assertTrue(
                get("deepread_cited")(Ctx(pipe, st, proj, pipe.stage("S14_introduction"), {"path": "07_manuscript/introduction.md"})).ok
            )

            # 5) Verify reusable author profile save/import & S20-S21 combined intake checklist
            profile_file = Path(td) / "author_profile.json"
            (proj / "00_input/author_info.json").write_text(
                json.dumps({
                    "authors": [{"name": "Alice Chen", "affiliations": ["1"], "orcid": "0000-0002-1825-0097"}],
                    "affiliations": [{"id": "1", "name": "Department of Cardiology, University Hospital"}],
                    "corresponding": {"name": "Alice Chen", "email": "alice@example.org", "address": "100 Medical Ave, City"},
                    "funding": "Supported by Clinical Science Grant 2025-01.",
                    "conflicts_of_interest": "None declared.",
                    "ethics_approval": "IRB-STUDY-SPECIFIC-999",
                }),
                encoding="utf-8",
            )
            rc_save, save_info = authorblock.sync_author_profile(proj, profile_path=profile_file, save_to_profile=True)
            self.assertEqual(rc_save, 0, msg=save_info)
            saved_prof_obj = json.loads(profile_file.read_text(encoding="utf-8"))
            self.assertNotIn("ethics_approval", saved_prof_obj)

            proj2 = Path(td) / "project2"
            (proj2 / ".wf").mkdir(parents=True)
            rc_imp, imp_info = authorblock.sync_author_profile(proj2, profile_path=profile_file)
            self.assertEqual(rc_imp, 0, msg=imp_info)
            chk_items = authorblock.missing_intake_checklist(proj2)
            self.assertTrue(any("Alice Chen" in item for item in chk_items), msg=chk_items)

            # 6) Verify method-agnostic R/Python fact builders + native patchwork auto-unpacking + shared-axis/heterogeneous multi-panel r_audit + comparator_composite + --bootstrap-facts/--scaffold-claims
            from analysis.results import context_template, fact_node
            from figures import r_audit

            base_py_ctx = context_template(population="Experimental or clinical cohort", timepoint="Endpoint", denominator="40 samples")
            py_node = fact_node(
                {"fold_change": 2.45, "p_adj": 0.0012},
                ctx=base_py_ctx,
                outcome="Gene expression fold change",
                comparison="Treated vs Control",
                model="Empirical Bayes moderated test",
                unit="fold change",
            )
            self.assertEqual(py_node["context"]["outcome"], "Gene expression fold change")

            # Verify comparator_composite requires comparator_basis in artifact_plan_sane
            (proj / "01_protocol/artifact_plan.json").write_text(
                json.dumps({
                    "main_figures": [{
                        "id": "Figure 1",
                        "title": "Figure 1. Multi-panel comparator layout.",
                        "content": "Panel A + Panel B.",
                        "file": "05_figures/out/Figure1.png",
                        "pdf": "05_figures/out/Figure1.pdf",
                        "script": "05_figures/code/fig1.R",
                        "renderer": "R",
                        "width": "double",
                        "archetype": "comparator_composite",
                        "source_results": ["03_analysis/results/clinical_summary.json"],
                    }],
                    "main_tables": [],
                }),
                encoding="utf-8",
            )
            self.assertFalse(get("artifact_plan_sane")(Ctx(pipe, st, proj, pipe.stage("S07_artifacts"), {})).ok)
            (proj / "01_protocol/artifact_plan.json").write_text(
                json.dumps({
                    "main_figures": [{
                        "id": "Figure 1",
                        "title": "Figure 1. Multi-panel comparator layout.",
                        "content": "Panel A + Panel B.",
                        "file": "05_figures/out/Figure1.png",
                        "pdf": "05_figures/out/Figure1.pdf",
                        "script": "05_figures/code/fig1.R",
                        "renderer": "R",
                        "width": "double",
                        "archetype": "comparator_composite",
                        "comparator_basis": "Modeled on @smith2025 Figure 2A-C heterogeneous multi-panel design",
                        "source_results": ["03_analysis/results/clinical_summary.json"],
                    }],
                    "main_tables": [],
                }),
                encoding="utf-8",
            )
            self.assertTrue(get("artifact_plan_sane")(Ctx(pipe, st, proj, pipe.stage("S07_artifacts"), {})).ok)

            rscript = shutil.which("Rscript")
            if rscript:
                r_test = Path(td) / "run_exports_and_plots.R"
                out_json = (proj / "03_analysis/results/clinical_summary.json").as_posix()
                svg_shared = (Path(td) / "shared_multi.svg").as_posix()
                meta_shared = (Path(td) / "shared_multi.json").as_posix()
                r_code = f"""
source("{(ROOT / 'tools/figures/r_style.R').as_posix()}")
source("{(ROOT / 'tools/figures/r_recipes.R').as_posix()}")
source("{(ROOT / 'tools/analysis/clinical_exports.R').as_posix()}")
library(patchwork)

# Ensure mold functions are absent while generic fact packaging works for ANY study design
stopifnot(!exists("medpaper_rcs_composite"), !exists("medpaper_calibration_composite"))

base_ctx <- medpaper_context(population="Eligible adult cohort", timepoint="Baseline", denominator="40 participants")
age_node <- medpaper_fact(
  list(n_total=40L, n_nonmissing=40L, mean=62.4, sd=8.12),
  outcome="Baseline age", comparison="Overall cohort", model="Descriptive summary", unit="years", ctx=base_ctx
)
sex_node <- medpaper_fact(
  list(n_total=40L, n_nonmissing=40L, n_female=18L, pct_female=45.0),
  outcome="Biological sex", comparison="Overall cohort", model="Descriptive proportions", unit="percentage",
  percentage_basis="Available non-missing Biological sex observations (N = 40) at Baseline", ctx=base_ctx
)
payload <- list(age = age_node, sex = sex_node)
writeLines(jsonlite::toJSON(payload, auto_unbox=TRUE, digits=6, pretty=TRUE), "{out_json}")

# Build a custom comparator-style 3-panel native patchwork figure:
# Left top + bottom share X axis [0, 10] (top omits redundant x_label); Right panel is 0-1 ROC (1:1 equal limits)
df_a <- data.frame(x=c(1, 5, 9), y=c(2.1, 4.5, 3.8))
p1 <- ggplot2::ggplot(df_a, ggplot2::aes(x=x, y=y)) + ggplot2::geom_line() +
  ggplot2::coord_cartesian(xlim=c(0, 10)) + ggplot2::labs(x=NULL, y="Signal intensity") + medpaper_theme()
p2 <- ggplot2::ggplot(df_a, ggplot2::aes(x=x, y=y)) + ggplot2::geom_point() +
  ggplot2::coord_cartesian(xlim=c(0, 10)) + ggplot2::labs(x="Time (hours)", y="Sample count") + medpaper_theme()
df_roc <- data.frame(fpr=c(0, 0.2, 1), tpr=c(0, 0.85, 1))
p3 <- ggplot2::ggplot(df_roc, ggplot2::aes(x=fpr, y=tpr)) +
  ggplot2::geom_abline(slope=1, intercept=0, linetype="dashed") + ggplot2::geom_path() +
  ggplot2::coord_equal(xlim=c(0, 1), ylim=c(0, 1)) + ggplot2::labs(x="1 - Specificity", y="Sensitivity") + medpaper_theme()

native_pw <- (p1 / p2) | p3
extracted <- medpaper_extract_panels(native_pw)
stopifnot(length(extracted) == 3L)

svglite::svglite("{svg_shared}", width=7, height=4.5, bg="white")
meta <- list(panels = Filter(Negate(is.null), lapply(extracted, medpaper_layers)))
print(native_pw)
grDevices::dev.off()
jsonlite::write_json(meta, "{meta_shared}", auto_unbox=TRUE, null="null")
"""
                r_test.write_text(r_code, encoding="utf-8")
                r_proc = subprocess.run([rscript, str(r_test)], capture_output=True, text=True, check=False)
                self.assertEqual(r_proc.returncode, 0, msg=f"R universal packaging/patchwork failed:\n{r_proc.stderr}\n{r_proc.stdout}")

                # Verify r_audit resolves shared X axis across stacked panels AND allows mixed ROC + non-ROC equal_axes_limits!
                rep_svg = r_audit.audit_svg(Path(svg_shared), json.loads(Path(meta_shared).read_text(encoding="utf-8")))
                self.assertTrue(rep_svg["elements"]["axis_labels"]["found"], msg=rep_svg["elements"])
                self.assertTrue(rep_svg["elements"]["equal_axes_limits"]["found"], msg=rep_svg["elements"])

                # Now run --bootstrap-facts on the R-exported JSON -> zero pending context!
                rc_boot = sync_claims.main(["--project", str(proj), "--bootstrap-facts"])
                self.assertEqual(rc_boot, 0)
                boot_facts = json.loads((proj / "01_protocol/study_facts.json").read_text(encoding="utf-8"))["numeric_facts"]
                self.assertEqual(len(boot_facts), 2)
                for f_entry in boot_facts.values():
                    for cv in f_entry["context"].values():
                        self.assertNotEqual(cv, "PENDING_CLINICAL_CONTEXT")

                # Build a three-line table and Results prose using exact exported values, then run --scaffold-claims!
                exported_raw = json.loads(Path(out_json).read_text(encoding="utf-8"))
                sex_vals = exported_raw["sex"]["values"]
                age_vals = exported_raw["age"]["values"]
                n_fem = sex_vals["n_female"]
                n_tot = sex_vals["n_nonmissing"]
                pct_fem = f"{sex_vals['pct_female']:.1f}"
                age_mean = f"{age_vals['mean']:.1f}"
                age_sd = f"{age_vals['sd']:.2f}"

                tbl_path = proj / "04_tables/main/Table_1.xlsx"
                write_table(
                    tbl_path,
                    sheet="Table 1",
                    title="Table 1. Baseline characteristics of the eligible adult cohort.",
                    header=["Characteristic", "Overall cohort"],
                    rows=[
                        ["Baseline age, mean (SD), years", f"{age_mean} ({age_sd})"],
                        ["Female biological sex, n (%)", f"{n_fem} ({pct_fem}%)"],
                    ],
                    footnotes=["Abbreviations: SD, standard deviation."],
                )
                (proj / "07_manuscript/results.md").write_text(
                    "# Results\n\n"
                    f"In the Eligible adult cohort (Overall cohort) at Baseline, descriptive proportions showed Female biological sex in {n_fem} of {n_tot} participants ({pct_fem}%).\n",
                    encoding="utf-8",
                )

                rc_scaf = sync_claims.main(["--project", str(proj), "--scaffold-claims"])
                self.assertEqual(rc_scaf, 0, msg=(proj / "07_manuscript/claim_bindings.json").read_text(encoding="utf-8"))
                self.assertEqual(
                    claims.validate_prose(proj, "07_manuscript/results.md", (proj / "07_manuscript/results.md").read_text(encoding="utf-8")),
                    [],
                )
                self.assertEqual(claims.validate_tables(proj, [tbl_path]), [])

                # Negative guard: ambiguous twin facts with identical numbers must emit AMBIGUOUS_SELECT_ONE (never guess!)
                raw_doc = json.loads(Path(out_json).read_text(encoding="utf-8"))
                twin_node = json.loads(json.dumps(raw_doc["age"]))
                twin_node["context"]["population"] = "Alternative cohort B"
                raw_doc["age_alt"] = twin_node
                Path(out_json).write_text(json.dumps(raw_doc, indent=2), encoding="utf-8")
                self.assertEqual(sync_claims.main(["--project", str(proj), "--bootstrap-facts"]), 0)
                (proj / "07_manuscript/claim_bindings.json").unlink()
                (proj / "07_manuscript/results.md").write_text(
                    f"# Results\n\nBaseline age was {age_mean} ({age_sd}) years.\n",
                    encoding="utf-8",
                )
                rc_amb = sync_claims.main(["--project", str(proj), "--scaffold-claims", "--file", "07_manuscript/results.md"])
                self.assertEqual(rc_amb, 2)
                amb_saved = json.loads((proj / "07_manuscript/claim_bindings.json").read_text(encoding="utf-8"))
                self.assertEqual(amb_saved["claims"][0]["fact_ids"], ["AMBIGUOUS_SELECT_ONE"])

    def test_16_multi_journal_switch_release_and_archive_folders(self) -> None:
        """Journal A freeze -> journal.py begin switch to Journal B -> Journal B freeze yields side-by-side <Journal>_<LocalDate> folders."""
        from datetime import datetime
        from wfcore import journalcontext, packagefreeze as pf

        local_today = datetime.now().astimezone().strftime("%Y%m%d")
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            (proj / "08_submission/bundle").mkdir(parents=True)
            (proj / ".wf").mkdir(parents=True)

            # 1) First journal ("BMJ Open") using standard `journal` key (no `journal_name` key)
            target_a = {
                "journal": "BMJ Open",
                "issn": "2044-6055",
                "article_type": "Original research",
                "submission_stage": "initial",
            }
            with mock.patch("wfcore.scientificfreeze.verify", return_value=(True, [], {"freeze_id": "SCI_FREEZE_1"})):
                journalcontext.begin(proj, target_a)

            (proj / "08_submission/bundle").mkdir(parents=True, exist_ok=True)
            (proj / "08_submission/bundle/manuscript.docx").write_bytes(b"PK\x03\x04journal-A-docx")
            (proj / "08_submission/bundle/manifest.json").write_text(
                json.dumps({"items": [{"role": "manuscript", "file": "08_submission/bundle/manuscript.docx", "upload": True}]}),
                encoding="utf-8",
            )
            for req in pf.REQUIRED_EVIDENCE:
                if not (proj / req).is_file():
                    (proj / req).write_text('{"ok":true}\n' if req.endswith(".json") else "guide A\n", encoding="utf-8")

            freeze_a = json.loads(pf.write_freeze(proj).read_text(encoding="utf-8"))
            rel_a = freeze_a["release_dir"]
            self.assertRegex(rel_a, rf"^08_submission/releases/BMJ_Open_{local_today}_\d{{6}}(?:_[A-Fa-f0-9]{{6}})?$")
            self.assertTrue(pf.verify_freeze(proj)[0])

            # 2) Switch to second journal ("Annals of Internal Medicine")
            target_b = {
                "journal": "Annals of Internal Medicine",
                "issn": "0003-4819",
                "article_type": "Original Research",
                "submission_stage": "initial",
            }
            with mock.patch("wfcore.scientificfreeze.verify", return_value=(True, [], {"freeze_id": "SCI_FREEZE_1"})):
                ctx_b = journalcontext.begin(proj, target_b)

            # Verify previous working files were archived under BMJ_Open_<LocalDate>_<Time> (NOT Previous_Journal!)
            prev_arch = str(ctx_b.get("previous_archive", ""))
            self.assertRegex(prev_arch, rf"^08_submission/journal_archives/BMJ_Open_{local_today}_\d{{6}}$")
            self.assertTrue((proj / prev_arch).is_dir())
            # And Journal A's final release package remains untouched!
            self.assertTrue((proj / rel_a / "manuscript.docx").is_file())

            # 3) Build & freeze Journal B package -> side-by-side Annals_of_Internal_Medicine_<LocalDate>_<Time> release!
            (proj / "08_submission/bundle").mkdir(parents=True, exist_ok=True)
            (proj / "08_submission/bundle/manuscript.docx").write_bytes(b"PK\x03\x04journal-B-docx")
            (proj / "08_submission/bundle/manifest.json").write_text(
                json.dumps({"items": [{"role": "manuscript", "file": "08_submission/bundle/manuscript.docx", "upload": True}]}),
                encoding="utf-8",
            )
            for req in pf.REQUIRED_EVIDENCE:
                if not (proj / req).is_file():
                    (proj / req).write_text('{"ok":true}\n' if req.endswith(".json") else "guide B\n", encoding="utf-8")

            freeze_b = json.loads(pf.write_freeze(proj).read_text(encoding="utf-8"))
            rel_b = freeze_b["release_dir"]
            self.assertRegex(
                rel_b,
                rf"^08_submission/releases/Annals_of_Internal_Medicine_{local_today}_\d{{6}}(?:_[A-Fa-f0-9]{{6}})?$",
            )
            self.assertTrue(pf.verify_freeze(proj)[0])

            # Both Journal A and Journal B release directories coexist cleanly under 08_submission/releases/
            release_dirs = sorted(p.name for p in (proj / "08_submission/releases").iterdir() if p.is_dir())
            self.assertEqual(len(release_dirs), 2, msg=release_dirs)
            self.assertTrue(any(d.startswith(f"BMJ_Open_{local_today}_") for d in release_dirs))
            self.assertTrue(any(d.startswith(f"Annals_of_Internal_Medicine_{local_today}_") for d in release_dirs))

    def test_17_s11b_rework_deadlock_multipage_previews_unicode_dashes_r_utf8_and_prewrite_close(self) -> None:
        """Verify all 5 workflow engine bug fixes: S11b rework future-stage barrier, multi-page table previews, en-dash/cutoff claims, R UTF-8 on Windows, and atomic prewrite close."""
        from figures import render_r
        from tables import render_preview
        from tables.threeline import write_table
        from wfcore import claims, registry, reviewrounds, revision
        from wfcore.checks.numbers import NUM_RE, _scrub
        from wfcore.packagefreeze import _sha256
        from wfcore.state import State

        pipe = registry.load()
        s11b_idx = pipe.stage("S11b_prewrite_review").index

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            for d in (
                "01_protocol",
                "03_analysis/code",
                "03_analysis/results",
                "04_tables/main",
                "04_tables/previews",
                "05_figures/code",
                "05_figures/out",
                "07_manuscript",
                ".wf",
            ):
                (proj / d).mkdir(parents=True, exist_ok=True)
            # Intentionally DO NOT create 04_displays/ so Bug 5 missing-parent-dir is exercised!
            self.assertFalse((proj / "04_displays").exists())

            st = State(proj, ".wf").create("medpaper", "1.32.0", "S11b_prewrite_review")

            # --- Bug 1 & Bug 2 verification ---
            (proj / "03_analysis/code/run.py").write_text("VALUE = 1\n", encoding="utf-8")
            (proj / "03_analysis/results/summary.json").write_text(
                json.dumps({
                    "wave_res": {
                        "context": {
                            "outcome": "Systolic blood pressure",
                            "population": "Adult cohort",
                            "comparison": "2021-2023 survey period",
                            "model": "Descriptive mean",
                            "timepoint": "2021-2023",
                            "unit": "mmHg",
                            "denominator": "1248 participants",
                        },
                        "values": {"mean": 128.4, "sd": 14.2, "n": 1248},
                    }
                }),
                encoding="utf-8",
            )
            (proj / "01_protocol/study_facts.json").write_text(
                json.dumps({
                    "numeric_facts": {
                        "f_sbp": {
                            "source": "03_analysis/results/summary.json",
                            "pointer": "/wave_res",
                            "context": {
                                "outcome": "Systolic blood pressure",
                                "population": "Adult cohort",
                                "comparison": "2021-2023 survey period",
                                "model": "Descriptive mean",
                                "timepoint": "2021-2023",
                                "unit": "mmHg",
                                "denominator": "1248 participants",
                            },
                        }
                    }
                }),
                encoding="utf-8",
            )
            tbl_path = proj / "04_tables/main/Table_1.xlsx"
            write_table(
                tbl_path,
                sheet="Table 1",
                title="Table 1. Cohort characteristics across 2021\u20132023.",
                header=["Baseline characteristic", "2021\u20132023"],
                rows=[["Systolic blood pressure, mmHg", "128.4 (14.2)"]],
                footnotes=["Values are mean (SD)."],
            )
            (proj / "04_tables/manifest.json").write_text(
                json.dumps({"tables": [{"id": "Table 1", "file": "04_tables/main/Table_1.xlsx", "sheet": "Table 1", "source_results": ["03_analysis/results/summary.json"]}]}),
                encoding="utf-8",
            )
            (proj / "04_tables/table_captions.md").write_text("# Table captions\n\n## Table 1\n\nCohort characteristics.\n", encoding="utf-8")
            (proj / "05_figures/legends.md").write_text("# Figure legends\n\n## Figure 1\n\nCohort overview across survey periods.\n", encoding="utf-8")
            (proj / "01_protocol/artifact_plan.json").write_text(
                json.dumps({
                    "main_tables": [{"id": "Table 1", "sheet": "Table 1", "file": "04_tables/main/Table_1.xlsx", "title": "Table 1.", "content": "SBP", "source_results": ["03_analysis/results/summary.json"]}],
                    "main_figures": [{
                        "id": "Figure 1",
                        "title": "Figure 1.",
                        "content": "Trend",
                        "file": "05_figures/out/Figure1.png",
                        "pdf": "05_figures/out/Figure1.pdf",
                        "script": "05_figures/code/fig1.R",
                        "renderer": "R",
                        "width": "single",
                        "archetype": "other",
                        "archetype_rationale": "Simple trend panel for UTF-8 R parse verification.",
                        "source_results": ["03_analysis/results/summary.json"],
                    }],
                }),
                encoding="utf-8",
            )

            # Seed an old 3-page preview set (Table_1.png, Table_1_p2.png, Table_1_p3.png) before revision snapshot
            for p_name in ("Table_1.png", "Table_1_p2.png", "Table_1_p3.png"):
                (proj / "04_tables/previews" / p_name).write_bytes(b"old-png")

            base_snap = revision.snapshot(proj)
            rev_doc = {
                "round_id": "R001",
                "schema_version": 2,
                "status": "active",
                "review_stage": "S11b_prewrite_review",
                "baseline": base_snap,
                "items": [{
                    "id": "fix_1",
                    "kind": "tables",
                    "change_type": "scientific",
                    "owning_stage": "S05_analysis",
                    "affected_sources": [
                        "03_analysis/code/run.py",
                        "04_tables/table_captions.md",
                        "05_figures/legends.md",
                    ],
                }],
            }
            revision.plan_scope(proj, pipe, rev_doc)

            # Bug 1 assertions: NO S22_polish, S23_package, S17_assemble, or any stage >= S11b!
            self.assertNotIn("S22_polish", rev_doc["validation_stages"])
            self.assertNotIn("S23_package", rev_doc["validation_stages"])
            self.assertNotIn("S17_assemble", rev_doc["validation_stages"])
            for sid in rev_doc["validation_stages"]:
                self.assertLess(pipe.stage(sid).index, s11b_idx, msg=f"Future stage {sid} leaked into S11b rework!")
            self.assertFalse(any(r.startswith("08_submission/") for r in rev_doc["rebuild_files"]))

            # Bug 2 assertions: render_preview cleans stale Table_1_p3.png & newly created/modified Table_1_p2.png causes ZERO scope_problems
            render_preview.render_all(proj, engine="python")
            self.assertFalse((proj / "04_tables/previews/Table_1_p3.png").exists(), "Stale _p3.png was not cleaned!")
            # Simulate a 2-page render creating a fresh Table_1_p2.png
            (proj / "04_tables/previews/Table_1_p2.png").write_bytes(b"fresh-page-2")
            self.assertEqual(revision.scope_problems(proj, rev_doc), [])

            # --- Bug 3 verification: Unicode en-dash header ("2021–2023") matches ASCII fact timepoint ("2021-2023") + year/age-cutoff scrub ---
            (proj / "07_manuscript/claim_bindings.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "claims": [{
                        "path": "04_tables/main/Table_1.xlsx",
                        "sheet": "Table 1",
                        "cell": "B3",
                        "label_cells": ["A3"],
                        "text": "128.4 (14.2)",
                        "fact_ids": ["f_sbp"],
                    }],
                }),
                encoding="utf-8",
            )
            self.assertEqual(claims.validate_tables(proj, [tbl_path]), [])

            scrubbed_ann = _scrub("Pooled 2018 & 2021\u20132023 waves in adults aged \u226545 years (n = 1,248)")
            self.assertEqual(NUM_RE.findall(scrubbed_ann), ["1248"])

            # --- Bug 4 verification: Windows Rscript UTF-8 named vector with \u2013 and literal UTF-8 under options(warn=2) ---
            rscript = shutil.which("Rscript")
            if rscript:
                fig_r = proj / "05_figures/code/fig1.R"
                fig_r.write_text(
                    'source(file.path(Sys.getenv("MEDPAPER_ROOT"), "tools/figures/r_style.R"))\n'
                    'd <- medpaper_result("03_analysis/results/summary.json")\n'
                    'pal <- c("2021\\u20132023" = "#009E73", "Baseline" = "#0072B2")\n'
                    'df <- data.frame(period = c("Baseline", "2021\\u20132023"), sbp = c(125.0, d$wave_res$values$mean))\n'
                    'p <- ggplot2::ggplot(df, ggplot2::aes(x = period, y = sbp, colour = period, group = 1)) +\n'
                    '  ggplot2::geom_point(size = 2) + ggplot2::geom_line(linewidth = 0.5) +\n'
                    '  ggplot2::scale_colour_manual(values = pal) +\n'
                    '  ggplot2::labs(x = "Survey period (2021\u20132023)", y = "Systolic BP (\u226545 years, mmHg)") +\n'
                    '  medpaper_theme()\n'
                    'medpaper_save(p, "05_figures/out/Figure1", width = "single", height_mm = 70)\n',
                    encoding="utf-8",
                )
                st.data["current"] = "S11_figures"
                st.save()
                res_fig = render_r.render(proj, "Figure 1")
                self.assertTrue(Path(res_fig["png"]).is_file())
                self.assertTrue(Path(res_fig["pdf"]).is_file())

            # --- Bug 5 verification: reviewrounds.close("prewrite") auto-creates 04_displays/ & recovers half-closed round ---
            st.data["current"] = "S11b_prewrite_review"
            st.save()
            rnd = reviewrounds.start(proj, "prewrite")
            rep_file = Path(td) / "prewrite_indep_report.md"
            inv_json = json.dumps({
                "reviewed_artifacts": rnd["reviewed_artifacts"],
                "finding_inventory_complete": True,
                "section_verdicts": {
                    "Statistical methods & results rigor": "no_actionable_findings",
                    "SCIE Original Article sufficiency": "no_actionable_findings",
                    "Display clarity & medical language": "no_actionable_findings",
                },
                "findings": [],
            })
            rep_md = (
                "# Pre-writing Independent Review\n\n"
                f"Round ID: {rnd['id']}\n\n"
                f"```json\n{inv_json}\n```\n\n"
                "## Statistical methods & results rigor\n\nMethods and estimators are sound across waves with appropriate variance handling and complete denominators.\n\n"
                "## SCIE Original Article sufficiency\n\nSample size and precision support Original Article publication without stop-loss concerns or missing comparisons.\n\n"
                "## Display clarity & medical language\n\nClinical labels, abbreviations, and visual hierarchy conform to peer-reviewed medical display standards.\n"
            )
            rep_file.write_text(rep_md, encoding="utf-8")
            reviewrounds.attach(proj, "prewrite", rep_file)
            closed_rec = reviewrounds.close(proj, "prewrite", changes=[], kept=[], unresolved=0, resolutions={})
            self.assertTrue((proj / "04_displays/prewrite_review.md").is_file())
            self.assertIsNotNone(closed_rec.get("closed_at"))

            # Simulate legacy half-closed state (closed_at saved, but 04_displays/prewrite_review.md missing) -> idempotent recovery!
            (proj / "04_displays/prewrite_review.md").unlink()
            recovered = reviewrounds.close(proj, "prewrite", changes=[], kept=[], unresolved=0, resolutions={})
            self.assertEqual(recovered["id"], rnd["id"])
            self.assertTrue((proj / "04_displays/prewrite_review.md").is_file())

    def test_18_cross_round_deleted_artifacts_and_shared_stage_outputs(self) -> None:
        """Universal cross-round deletion/recreation state machine (Bug 6) and shared cumulative stage outputs in S08 (Bug 7)."""
        import argparse
        import rework
        from wfcore import registry, revision
        from wfcore.checks import Ctx
        from wfcore.checks.fsx import no_future_artifacts, single_section_written
        from wfcore.checks.revisions import revision_rounds_closed
        from wfcore.packagefreeze import _sha256
        from wfcore.state import State

        pipe = registry.load()
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            for d in (
                "01_protocol",
                "04_tables/main",
                "04_tables/supp",
                "04_tables/previews",
                "04_tables/qc",
                "05_figures",
                "07_manuscript",
                ".wf/revisions",
            ):
                (proj / d).mkdir(parents=True, exist_ok=True)

            st = State(proj, ".wf").create("medpaper", "1.32.0", "S11b_prewrite_review")

            # --- Part A: Cross-round artifact creation -> legitimate deletion -> unrelated round -> tampering guards -> recreation ---
            t_main = proj / "04_tables/main/Table_1.xlsx"
            t_supp = proj / "04_tables/supp/Table_S2.xlsx"
            p_p1 = proj / "04_tables/previews/Table_1.png"
            p_p3 = proj / "04_tables/previews/Table_1_p3.png"
            legends = proj / "05_figures/legends.md"
            t_main.write_bytes(b"main-v1")
            t_supp.write_bytes(b"supp-v1")
            p_p1.write_bytes(b"page1-v1")
            p_p3.write_bytes(b"page3-v1")
            legends.write_text("# Figure legends\n\n## Figure 1\n\nInitial legend.\n", encoding="utf-8")

            # Round R001: creates/modifies Table_S2.xlsx and Table_1_p3.png
            r1 = {
                "schema_version": 2,
                "round_id": "R001",
                "status": "complete",
                "review_stage": "S11b_prewrite_review",
                "baseline": {},
                "allowed_files": [
                    "04_tables/main/Table_1.xlsx",
                    "04_tables/supp/Table_S2.xlsx",
                    "04_tables/previews/Table_1.png",
                ],
                "validation": {
                    "ok": True,
                    "input_signature": "sig-r1",
                    "results": [{"check": "revision_scope_unchanged", "ok": True}],
                    "artifact_hashes": {
                        "04_tables/main/Table_1.xlsx": _sha256(t_main),
                        "04_tables/supp/Table_S2.xlsx": _sha256(t_supp),
                        "04_tables/previews/Table_1.png": _sha256(p_p1),
                        "04_tables/previews/Table_1_p3.png": _sha256(p_p3),
                    },
                },
                "items": [{
                    "id": "R001-01",
                    "status": "done",
                    "validated_by": ["tables_threeline"],
                    "changed_files": [
                        {"path": "04_tables/main/Table_1.xlsx", "sha256": _sha256(t_main)},
                        {"path": "04_tables/supp/Table_S2.xlsx", "sha256": _sha256(t_supp)},
                        {"path": "04_tables/previews/Table_1_p3.png", "sha256": _sha256(p_p3)},
                    ],
                }],
            }
            (proj / ".wf/revisions/R001.json").write_text(json.dumps(r1, indent=2), encoding="utf-8")
            ctx_s11b = Ctx(pipe, st, proj, pipe.stage("S11b_prewrite_review"), {"check": "revision_rounds_closed"})
            self.assertTrue(revision_rounds_closed(ctx_s11b).ok)

            # Round R002: legitimately removes redundant Table_S2.xlsx (explicitly in allowed_files) AND
            # orphan page Table_1_p3.png (via dynamic multipage preview scope).
            # First test rework.py _cmd_mark --auto-changed to verify downstream deletions are auto-recorded!
            r2_base = revision.snapshot(proj)
            t_main.write_bytes(b"main-v2-compact")
            p_p1.write_bytes(b"page1-v2-compact")
            t_supp.unlink()
            p_p3.unlink()

            st.data["active_revision_round"] = "R002"
            st.save()
            r2_active = {
                "schema_version": 2,
                "round_id": "R002",
                "status": "active",
                "review_stage": "S11b_prewrite_review",
                "baseline": r2_base,
                "allowed_files": [
                    "04_tables/main/Table_1.xlsx",
                    "04_tables/supp/Table_S2.xlsx",
                    "04_tables/previews/Table_1.png",
                ],
                "items": [{
                    "id": "R002-01",
                    "kind": "tables",
                    "change_type": "layout",
                    "owning_stage": "S10_tables",
                    "affected_sources": ["04_tables/main/Table_1.xlsx"],
                    "acceptance_criteria": ["Compact layout without orphan pages"],
                    "status": "pending",
                    "changed_files": [],
                    "validated_by": [],
                }],
            }
            (proj / ".wf/revisions/R002.json").write_text(json.dumps(r2_active, indent=2), encoding="utf-8")
            mark_args = argparse.Namespace(
                item="R002-01",
                summary="Merged redundant supplementary table and eliminated orphan third preview page.",
                validated_by=["tables_threeline"],
                changed_file=[],
                checked_file=[],
                deleted_file=[],
                auto_changed=True,
            )
            self.assertEqual(rework._cmd_mark(mark_args, proj, st), 0)
            r2_marked = json.loads((proj / ".wf/revisions/R002.json").read_text(encoding="utf-8"))
            del_paths = sorted(
                x["path"] for x in r2_marked["items"][0]["changed_files"] if x.get("deleted")
            )
            self.assertEqual(
                del_paths,
                ["04_tables/previews/Table_1_p3.png", "04_tables/supp/Table_S2.xlsx"],
            )

            # Also verify backward compatibility with ALREADY-CLOSED historical R002.json where
            # item.changed_files did NOT list deleted downstream files (only validation.artifact_hashes omitted them)!
            r2_legacy_closed = {
                "schema_version": 2,
                "round_id": "R002",
                "status": "complete",
                "review_stage": "S11b_prewrite_review",
                "baseline": r2_base,
                "allowed_files": [
                    "04_tables/main/Table_1.xlsx",
                    "04_tables/supp/Table_S2.xlsx",
                    "04_tables/previews/Table_1.png",
                ],
                "validation": {
                    "ok": True,
                    "input_signature": "sig-r2",
                    "results": [{"check": "revision_scope_unchanged", "ok": True}],
                    "artifact_hashes": {
                        "04_tables/main/Table_1.xlsx": _sha256(t_main),
                        "04_tables/previews/Table_1.png": _sha256(p_p1),
                    },
                },
                "items": [{
                    "id": "R002-01",
                    "status": "done",
                    "validated_by": ["tables_threeline"],
                    "changed_files": [{"path": "04_tables/main/Table_1.xlsx", "sha256": _sha256(t_main)}],
                }],
            }
            (proj / ".wf/revisions/R002.json").write_text(json.dumps(r2_legacy_closed, indent=2), encoding="utf-8")
            st.data.pop("active_revision_round", None)
            st.save()
            res_after_r2 = revision_rounds_closed(ctx_s11b)
            self.assertTrue(res_after_r2.ok, msg=res_after_r2.detail)

            # Round R003: unrelated revision editing 05_figures/legends.md -> deleted status from R002 must persist!
            r3_base = revision.snapshot(proj)
            legends.write_text("# Figure legends\n\n## Figure 1\n\nUpdated legend after review.\n", encoding="utf-8")
            r3_closed = {
                "schema_version": 2,
                "round_id": "R003",
                "status": "complete",
                "review_stage": "S11b_prewrite_review",
                "baseline": r3_base,
                "allowed_files": ["05_figures/legends.md"],
                "validation": {
                    "ok": True,
                    "input_signature": "sig-r3",
                    "results": [{"check": "revision_scope_unchanged", "ok": True}],
                    "artifact_hashes": {"05_figures/legends.md": _sha256(legends)},
                },
                "items": [{
                    "id": "R003-01",
                    "status": "done",
                    "validated_by": ["legends_cover_plan"],
                    "changed_files": [{"path": "05_figures/legends.md", "sha256": _sha256(legends)}],
                }],
            }
            (proj / ".wf/revisions/R003.json").write_text(json.dumps(r3_closed, indent=2), encoding="utf-8")
            self.assertTrue(revision_rounds_closed(ctx_s11b).ok)

            # Negative guard 1: sneaking a legitimately deleted file back onto disk must FAIL!
            t_supp.write_bytes(b"sneaked-back")
            res_reappear = revision_rounds_closed(ctx_s11b)
            self.assertFalse(res_reappear.ok)
            self.assertIn("deleted source reappeared", res_reappear.detail)
            t_supp.unlink()

            # Negative guard 2: unauthorized deletion of an active artifact (Table_1.xlsx) must FAIL!
            saved_main = t_main.read_bytes()
            t_main.unlink()
            res_missing = revision_rounds_closed(ctx_s11b)
            self.assertFalse(res_missing.ok)
            self.assertIn("changed source missing (04_tables/main/Table_1.xlsx)", res_missing.detail)
            t_main.write_bytes(saved_main)
            self.assertTrue(revision_rounds_closed(ctx_s11b).ok)

            # Round R004: legitimately re-creating Table_1_p3.png in a later round supersedes R002 deletion!
            r4_base = revision.snapshot(proj)
            p_p3.write_bytes(b"page3-recreated-v4")
            r4_closed = {
                "schema_version": 2,
                "round_id": "R004",
                "status": "complete",
                "review_stage": "S11b_prewrite_review",
                "baseline": r4_base,
                "allowed_files": ["04_tables/main/Table_1.xlsx", "04_tables/previews/Table_1.png"],
                "validation": {
                    "ok": True,
                    "input_signature": "sig-r4",
                    "results": [{"check": "revision_scope_unchanged", "ok": True}],
                    "artifact_hashes": {
                        "04_tables/main/Table_1.xlsx": _sha256(t_main),
                        "04_tables/previews/Table_1.png": _sha256(p_p1),
                        "04_tables/previews/Table_1_p3.png": _sha256(p_p3),
                    },
                },
                "items": [{
                    "id": "R004-01",
                    "status": "done",
                    "validated_by": ["tables_threeline"],
                    "changed_files": [{"path": "04_tables/previews/Table_1_p3.png", "sha256": _sha256(p_p3)}],
                }],
            }
            (proj / ".wf/revisions/R004.json").write_text(json.dumps(r4_closed, indent=2), encoding="utf-8")
            self.assertTrue(revision_rounds_closed(ctx_s11b).ok)

            # --- Part B: Bug 7 universal check — shared cumulative outputs (claim_bindings.json, analysis_contract.json) ---
            st.complete("S10_tables", "S11_figures")
            st.complete("S11_figures", "S11b_prewrite_review")
            st.complete("S11b_prewrite_review", "S08_methods")
            (proj / "07_manuscript/claim_bindings.json").write_text('{"schema_version":1,"claims":[]}\n', encoding="utf-8")
            (proj / "07_manuscript/methods.md").write_text("# Methods\n\nStudy design and statistical methods.\n", encoding="utf-8")

            ctx_s08 = Ctx(pipe, st, proj, pipe.stage("S08_methods"), {"check": "single_section_written"})
            res_single_ok = single_section_written(ctx_s08)
            self.assertTrue(res_single_ok.ok, msg=res_single_ok.detail)
            res_nofut_ok = no_future_artifacts(Ctx(pipe, st, proj, pipe.stage("S08_methods"), {"check": "no_future_artifacts"}))
            self.assertTrue(res_nofut_ok.ok, msg=res_nofut_ok.detail)

            # Prematurely creating a future prose draft (results.md at S08) must STILL be blocked!
            (proj / "07_manuscript/results.md").write_text("# Results\n\nPremature draft.\n", encoding="utf-8")
            res_single_fail = single_section_written(ctx_s08)
            self.assertFalse(res_single_fail.ok)
            self.assertIn("07_manuscript/results.md", res_single_fail.detail)

    def test_19_thousand_grouping_lists_range_dash_parity_and_prose_context_numbers(self) -> None:
        """Universal verification of Bug 8 (grouped thousands in prose lists/periods), Bug 9 (en-dash range_dash vs claims), and Bug 10 (fact context numbers & verified constants in prose)."""
        from manuscript import sync_claims
        from tables.threeline import write_table
        from text import polish as text_polish
        from wfcore import claims, registry
        from wfcore.checks import Ctx
        from wfcore.checks.numbers import NUM_RE, _offenders, _scrub, normalize_grouping, numbers_cross_match
        from wfcore.state import State

        pipe = registry.load()

        # --- Bug 8: normalize_grouping handles comma-separated lists, fractions, and sentence-ending periods ---
        self.assertEqual(
            normalize_grouping("Counts were (1,381, 362, and 86) across 15,217, 18,018, and 16,746."),
            "Counts were (1381, 362, and 86) across 15217, 18018, and 16746.",
        )
        self.assertEqual(normalize_grouping("Events occurred in 758/1,352, 56.1%."), "Events occurred in 758/1352, 56.1%.")
        # Non-thousand lists and malformed groupings must STILL remain untouched
        self.assertEqual(normalize_grouping("1, 2, 3"), "1, 2, 3")
        self.assertEqual(normalize_grouping("1,234,56"), "1,234,56")
        self.assertEqual(normalize_grouping("12,34,567"), "12,34,567")
        self.assertEqual(
            _offenders(
                "Counts were (1,381, 362, and 86) in 16,746.",
                {1381.0, 362.0, 86.0, 16746.0},
                {"1381", "362", "86", "16746"},
                set(),
            ),
            [],
        )

        # Bare 4-digit sample counts ("2015 cases") must NOT be scrubbed, while calendar grammar ("in 2015", "aged 45 years or older") IS scrubbed
        self.assertEqual(
            NUM_RE.findall(_scrub("From 2015 to 2023 and in 2018, adults aged 45 years or older contributed 2015 cases.")),
            ["2015"],
        )

        # --- Bug 9 & Bug 10: Multi-wave en-dash ("2021–2023") + single-year/subgroup context numbers + verified protocol constants ---
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            for d in ("01_protocol", "03_analysis/results", "04_tables/main", "07_manuscript", ".wf"):
                (proj / d).mkdir(parents=True, exist_ok=True)
            st = State(proj, ".wf").create("medpaper", "1.32.0", "S09_results")

            (proj / "01_protocol/protocol_final.md").write_text(
                "# Protocol\n\nParticipants required at least 120 days of continuous follow-up.\n",
                encoding="utf-8",
            )
            (proj / "03_analysis/results/number_allowlist.tsv").write_text(
                "120\tconstant\t01_protocol/protocol_final.md\tMinimum continuous follow-up window defined in final protocol.\n",
                encoding="utf-8",
            )

            results_payload = {
                "prev_2015": {
                    "context": {
                        "outcome": "Hypertension control",
                        "population": "Eligible adult cohort",
                        "comparison": "Overall cohort",
                        "model": "Survey-weighted proportion",
                        "timepoint": "2015",
                        "unit": "percentage",
                        "denominator": "15,217 participants",
                        "percentage_basis": "Available non-missing Eligible adult cohort observations",
                    },
                    "values": {"n_events": 1887, "n_nonmissing": 15217, "pct": 12.4},
                },
                "prev_2018": {
                    "context": {
                        "outcome": "Hypertension control",
                        "population": "Eligible adult cohort",
                        "comparison": "Overall cohort",
                        "model": "Survey-weighted proportion",
                        "timepoint": "2018",
                        "unit": "percentage",
                        "denominator": "18,018 participants",
                        "percentage_basis": "Available non-missing Eligible adult cohort observations",
                    },
                    "values": {"n_events": 2847, "n_nonmissing": 18018, "pct": 15.8},
                },
                "prev_2021_2023": {
                    "context": {
                        "outcome": "Hypertension control",
                        "population": "Eligible adult cohort",
                        "comparison": "Overall cohort",
                        "model": "Survey-weighted proportion",
                        "timepoint": "2021-2023",
                        "unit": "percentage",
                        "denominator": "16,746 participants",
                        "percentage_basis": "Available non-missing Eligible adult cohort observations",
                    },
                    "values": {"n_events": 3282, "n_nonmissing": 16746, "pct": 19.6},
                },
                "sub_bmi28_dose": {
                    "context": {
                        "outcome": "Hypertension control",
                        "population": "Adults with BMI >= 28 kg/m2",
                        "comparison": "100 mg vs 50 mg",
                        "model": "Multivariable logistic regression",
                        "timepoint": "2021-2023",
                        "unit": "Adjusted odds ratio (95% CI)",
                        "denominator": "1,381 overweight subgroup participants",
                    },
                    "values": {"aor": 1.48, "ci_low": 1.15, "ci_high": 1.91},
                },
            }
            (proj / "03_analysis/results/main.json").write_text(json.dumps(results_payload, indent=2), encoding="utf-8")
            self.assertEqual(sync_claims.main(["--project", str(proj), "--bootstrap-facts"]), 0)

            # Build Table 1 for numbers_cross_match verification with grouped thousands across all 3 waves
            tbl_path = proj / "04_tables/main/Table_1.xlsx"
            write_table(
                tbl_path,
                sheet="Table 1",
                title="Table 1. Longitudinal hypertension control across 2015, 2018, and 2021\u20132023.",
                header=["Outcome", "2015 (n = 15,217)", "2018 (n = 18,018)", "2021\u20132023 (n = 16,746)"],
                rows=[["Hypertension control, n (%)", "1,887 (12.4%)", "2,847 (15.8%)", "3,282 (19.6%)"]],
                footnotes=["Values are count (percentage)."],
            )
            (proj / "01_protocol/artifact_plan.json").write_text(
                json.dumps({"main_tables": [{"id": "Table 1", "sheet": "Table 1", "file": "04_tables/main/Table_1.xlsx"}], "main_figures": []}),
                encoding="utf-8",
            )

            # Draft Results with:
            # 1) Unbound lead-in containing calendar years, age cutoff, and verified protocol constant (120 days)
            # 2) Joint 3-wave sentence with grouped thousands, single years ("2015", "2018"), and en-dash ("2021–2023")
            # 3) Subgroup sentence with context-embedded numbers ("BMI >= 28 kg/m2", "100 mg vs 50 mg") + en-dash ("2021–2023")
            s_lead = "From 2015 to 2023, analytic eligibility required participants aged 45 years or older with at least 120 days of follow-up."
            s_waves = (
                "In the Eligible adult cohort (Overall cohort), survey-weighted proportion of Hypertension control increased "
                "from 1,887/15,217, 12.4% in 2015 and 2,847/18,018, 15.8% in 2018 to 3,282/16,746, 19.6% in 2021\u20132023 (Table 1)."
            )
            s_sub = (
                "Among Adults with BMI >= 28 kg/m2, comparing 100 mg vs 50 mg in Multivariable logistic regression "
                "during 2021\u20132023 yielded higher Hypertension control (adjusted odds ratio 1.48; 95% CI, 1.15 to 1.91)."
            )
            res_md_text = f"# Results\n\n{s_lead}\n\n{s_waves}\n\n{s_sub}\n"
            (proj / "07_manuscript/results.md").write_text(res_md_text, encoding="utf-8")

            # Verify ZERO blocking range_dash errors in polish.py AND automatic scaffold + ZERO validate_prose errors!
            style_issues = text_polish.lint_style("07_manuscript/results.md", res_md_text)
            self.assertFalse(
                any(i["kind"] == "range_dash" and i["severity"] == "blocking" for i in style_issues),
                msg=style_issues,
            )

            rc_scaf = sync_claims.main(["--project", str(proj), "--scaffold-claims"])
            self.assertEqual(rc_scaf, 0, msg=(proj / "07_manuscript/claim_bindings.json").read_text(encoding="utf-8"))
            self.assertEqual(claims.validate_prose(proj, "07_manuscript/results.md", res_md_text), [])
            self.assertEqual(claims.validate_tables(proj, [tbl_path]), [])

            # Verify numbers_cross_match succeeds on grouped thousands ("3,282" vs "3,282") and ignores years ("2015", "2018")
            cm_res = numbers_cross_match(Ctx(pipe, st, proj, pipe.stage("S09_results"), {"check": "numbers_cross_match"}))
            self.assertTrue(cm_res.ok, msg=cm_res.detail)

            # Verify --reanchor smoothly adapts ASCII "2021-2023" observations when polished to en-dash "2021–2023"
            cb_doc = json.loads((proj / "07_manuscript/claim_bindings.json").read_text(encoding="utf-8"))
            mutated = 0
            for r in cb_doc["claims"]:
                if r.get("path") == "07_manuscript/results.md" and any("sub_bmi28_dose" in fid for fid in r.get("fact_ids", [])):
                    target_fid = next(fid for fid in r["fact_ids"] if "sub_bmi28_dose" in fid)
                    r["text"] = s_sub.replace("2021\u20132023", "2021-2023")
                    r["context_evidence"][target_fid]["observations"]["timepoint"] = "2021-2023"
                    mutated += 1
            self.assertEqual(mutated, 1)
            (proj / "07_manuscript/claim_bindings.json").write_text(json.dumps(cb_doc, indent=2), encoding="utf-8")
            rc_re, info_re = sync_claims.sync_bindings(proj, only_file="07_manuscript/results.md", reanchor=True)
            self.assertEqual(rc_re, 0, msg=info_re)
            self.assertEqual(info_re["claims_reanchored"], 1)
            cb_after = json.loads((proj / "07_manuscript/claim_bindings.json").read_text(encoding="utf-8"))
            sub_after = next(r for r in cb_after["claims"] if r.get("path") == "07_manuscript/results.md" and any("sub_bmi28_dose" in fid for fid in r.get("fact_ids", [])))
            target_fid = next(fid for fid in sub_after["fact_ids"] if "sub_bmi28_dose" in fid)
            self.assertEqual(sub_after["context_evidence"][target_fid]["observations"]["timepoint"], "2021\u20132023")
            self.assertEqual(claims.validate_prose(proj, "07_manuscript/results.md", res_md_text), [])

            # Negative guard 1: unverified invented number in unbound sentence ("999 days") MUST still fail!
            bad_md = res_md_text.replace("120 days", "999 days")
            self.assertTrue(claims.validate_prose(proj, "07_manuscript/results.md", bad_md))

            # Negative guard 2: context number ("28" or "100") placed into a table result-body cell MUST still fail!
            write_table(
                tbl_path,
                sheet="Table 1",
                title="Table 1. Longitudinal hypertension control.",
                header=["Outcome", "2021\u20132023"],
                rows=[["Hypertension control, Adjusted odds ratio (95% CI)", "100"]],
                footnotes=["Values are aOR."],
            )
            bad_cb = {
                "schema_version": 1,
                "claims": [{
                    "path": "04_tables/main/Table_1.xlsx",
                    "sheet": "Table 1",
                    "cell": "B3",
                    "label_cells": ["A3"],
                    "text": "100",
                    "fact_ids": ["sub_bmi28_dose"],
                }],
            }
            (proj / "07_manuscript/claim_bindings.json").write_text(json.dumps(bad_cb), encoding="utf-8")
            self.assertTrue(claims.validate_tables(proj, [tbl_path]))

    def test_20_full_manuscript_chapter_scoped_sourceclaims_and_protocol_constants(self) -> None:
        """Universal Bug 11 verification: chapter-scoped & sentence-level sourceclaims.py + full_manuscript.md protocol constants + S14/S17 gate parity."""
        from manuscript import sync_claims
        from wfcore import claims, registry
        from wfcore.checks import Ctx, load_all
        from wfcore.checks.numbers import numbers_have_provenance
        from wfcore.state import State

        load_all()
        pipe = registry.load()

        # Verify S14_introduction and S17_assemble now declare numbers_have_provenance
        s14_checks = [g["check"] for g in pipe.stage("S14_introduction").gate]
        s17_paths = [g.get("path") for g in pipe.stage("S17_assemble").gate if g["check"] == "numbers_have_provenance"]
        self.assertIn("numbers_have_provenance", s14_checks)
        self.assertIn("07_manuscript/full_manuscript.md", s17_paths)

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            for d in ("01_protocol", "03_analysis/results", "07_manuscript", ".wf"):
                (proj / d).mkdir(parents=True, exist_ok=True)
            st = State(proj, ".wf").create("medpaper", "1.32.0", "S19_human_review")

            # Protocol documents design constants (28 regions, 24 months, age 65 policy threshold)
            (proj / "01_protocol/protocol_final.md").write_text(
                "# Protocol\n\nSampling covered 28 administrative regions with a 24-month assessment window and age 65 policy eligibility.\n",
                encoding="utf-8",
            )
            (proj / "03_analysis/results/number_allowlist.tsv").write_text(
                "28\tconstant\t01_protocol/protocol_final.md\tNumber of administrative regions in the national sampling frame.\n"
                "24\tconstant\t01_protocol/protocol_final.md\tPreplanned 24-month clinical assessment lookback window.\n"
                "65\tconstant\t01_protocol/protocol_final.md\tStatutory age 65 threshold for preventive care policy.\n",
                encoding="utf-8",
            )

            (proj / "03_analysis/results/primary.json").write_text(
                json.dumps({
                    "main_or": {
                        "context": {
                            "outcome": "Preventive screening uptake",
                            "population": "Eligible adult cohort",
                            "comparison": "Post-policy vs pre-policy",
                            "model": "Multivariable Poisson regression",
                            "timepoint": "2021-2023",
                            "unit": "Adjusted prevalence ratio (95% CI)",
                            "denominator": "14,200 participants",
                        },
                        "values": {"apr": 1.36, "ci_low": 1.18, "ci_high": 1.57},
                    }
                }),
                encoding="utf-8",
            )
            self.assertEqual(sync_claims.main(["--project", str(proj), "--bootstrap-facts"]), 0)

            intro_md = (
                "# Introduction\n\n"
                "Preventive care policies targeting adults at age 65 have expanded nationwide [@framework1995]. "
                "Here we evaluated the 2015, 2018, and 2021\u20132023 waves in adults aged 45 years or older [@policy2020].\n"
            )
            methods_md = (
                "# Methods\n\n"
                "The longitudinal survey sampled 28 administrative regions across 2011/2013/2015/2018/2020 "
                "among adults aged \u226545 years [@cohort2014]. "
                "Outcomes were assessed within a 24-month window using robust Poisson models [@zou2004].\n"
            )
            res_sent = (
                "In the Eligible adult cohort comparing Post-policy vs pre-policy, Multivariable Poisson regression "
                "during 2021\u20132023 showed higher Preventive screening uptake (adjusted prevalence ratio 1.36; 95% CI, 1.18 to 1.57)."
            )
            results_md = f"# Results\n\n{res_sent}\n"
            # Discussion paragraph has TWO sentences in the SAME paragraph:
            # Sentence 1: our own bound study finding (has numbers, no [@citekey])
            # Sentence 2: qualitative mechanistic discussion with [@mech2023] (no external numbers)
            disc_own_sent = (
                "In the Eligible adult cohort (Post-policy vs pre-policy), Multivariable Poisson regression in 2021\u20132023 "
                "yielded Preventive screening uptake with an adjusted prevalence ratio of 1.36 (95% CI, 1.18 to 1.57)."
            )
            disc_md = (
                "# Discussion\n\n"
                f"{disc_own_sent} This finding aligns with behavioral health-service models in primary care [@mech2023].\n"
            )
            refs_md = (
                "# References\n\n"
                "1. Author A, et al. Cohort profile. Int J Epidemiol. 2014;43(1):61-68.\n"
            )

            (proj / "07_manuscript/introduction.md").write_text(intro_md, encoding="utf-8")
            (proj / "07_manuscript/methods.md").write_text(methods_md, encoding="utf-8")
            (proj / "07_manuscript/results.md").write_text(results_md, encoding="utf-8")
            (proj / "07_manuscript/discussion.md").write_text(disc_md, encoding="utf-8")

            self.assertEqual(sync_claims.main(["--project", str(proj), "--scaffold-claims"]), 0)

            full_md = "\n\n".join(["# Abstract\n\nQualitative summary.", intro_md.strip(), methods_md.strip(), results_md.strip(), disc_md.strip(), refs_md.strip()]) + "\n"
            (proj / "07_manuscript/full_manuscript.md").write_text(full_md, encoding="utf-8")
            assembled_cb = claims.assembled_bindings(proj, full_md)
            (proj / "07_manuscript/claim_bindings.json").write_text(json.dumps(assembled_cb, indent=2), encoding="utf-8")

            # 1) S14 Introduction, S08 Methods, S16 Discussion, and S19 full_manuscript ALL pass cleanly!
            for sid, rel_p in (
                ("S14_introduction", "07_manuscript/introduction.md"),
                ("S08_methods", "07_manuscript/methods.md"),
                ("S16_discussion", "07_manuscript/discussion.md"),
                ("S19_human_review", "07_manuscript/full_manuscript.md"),
            ):
                res_ok = numbers_have_provenance(Ctx(pipe, st, proj, pipe.stage(sid), {"path": rel_p}))
                self.assertTrue(res_ok.ok, msg=f"{sid} ({rel_p}) failed: {res_ok.detail}")

            # 2) Negative guard A: genuine unbound external cited number in Introduction or Discussion MUST be blocked at S14, S17, and S19!
            bad_intro = intro_md + "\nA prior national survey reported a 42.7% uptake rate [@prior2022].\n"
            (proj / "07_manuscript/introduction.md").write_text(bad_intro, encoding="utf-8")
            res_bad_s14 = numbers_have_provenance(Ctx(pipe, st, proj, pipe.stage("S14_introduction"), {"path": "07_manuscript/introduction.md"}))
            self.assertFalse(res_bad_s14.ok)
            self.assertIn("source_claims", res_bad_s14.detail)

            bad_full = full_md.replace(intro_md.strip(), bad_intro.strip())
            (proj / "07_manuscript/full_manuscript.md").write_text(bad_full, encoding="utf-8")
            res_bad_s19 = numbers_have_provenance(Ctx(pipe, st, proj, pipe.stage("S19_human_review"), {"path": "07_manuscript/full_manuscript.md"}))
            self.assertFalse(res_bad_s19.ok)
            self.assertIn("source_claims", res_bad_s19.detail)

            # 3) Negative guard B: unprovenanced number in # Methods (not in results JSON and not in allowlist) MUST fail!
            (proj / "07_manuscript/full_manuscript.md").write_text(full_md.replace("28 administrative regions", "999 administrative regions"), encoding="utf-8")
            res_bad_meth = numbers_have_provenance(Ctx(pipe, st, proj, pipe.stage("S19_human_review"), {"path": "07_manuscript/full_manuscript.md"}))
            self.assertFalse(res_bad_meth.ok)
            self.assertIn("999", res_bad_meth.detail)

    def test_21_cross_checkpoint_revision_drift_isolation_and_same_stage_guard(self) -> None:
        """Universal Bug 12 verification: S11b closed revision receipts do not block later S13/S17 updates at S19/S24, while same-checkpoint drift and incomplete historical rounds still fail."""
        from wfcore import registry
        from wfcore.checks import Ctx
        from wfcore.checks.revisions import revision_rounds_closed
        from wfcore.packagefreeze import _sha256
        from wfcore.state import State

        pipe = registry.load()
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            for d in ("03_analysis", "06_refs", "07_manuscript", ".wf/revisions"):
                (proj / d).mkdir(parents=True, exist_ok=True)
            st = State(proj, ".wf").create("medpaper", "1.32.0", "S11b_prewrite_review")

            notes_p = proj / "03_analysis/notes.md"
            claims_p = proj / "07_manuscript/claim_bindings.json"
            lib_p = proj / "06_refs/library.json"
            notes_p.write_text("# Notes\n\nS11b analysis notes.\n", encoding="utf-8")
            claims_p.write_text('{"schema_version":1,"claims":[{"path":"04_tables/main/Table_1.xlsx"}]}\n', encoding="utf-8")
            lib_p.write_text('{"entries":[{"citekey":"comp2023"}]}\n', encoding="utf-8")

            r1_s11b = {
                "schema_version": 2,
                "round_id": "R001",
                "status": "complete",
                "review_stage": "S11b_prewrite_review",
                "baseline": {},
                "allowed_files": ["03_analysis/notes.md", "07_manuscript/claim_bindings.json", "06_refs/library.json"],
                "validation": {
                    "ok": True,
                    "input_signature": "sig-s11b",
                    "results": [{"check": "revision_scope_unchanged", "ok": True}],
                    "artifact_hashes": {
                        "03_analysis/notes.md": _sha256(notes_p),
                        "07_manuscript/claim_bindings.json": _sha256(claims_p),
                        "06_refs/library.json": _sha256(lib_p),
                    },
                },
                "items": [{
                    "id": "R001-01",
                    "status": "done",
                    "validated_by": ["writing_ready"],
                    "changed_files": [
                        {"path": "03_analysis/notes.md", "sha256": _sha256(notes_p)},
                        {"path": "07_manuscript/claim_bindings.json", "sha256": _sha256(claims_p)},
                    ],
                }],
            }
            (proj / ".wf/revisions/R001.json").write_text(json.dumps(r1_s11b, indent=2), encoding="utf-8")

            # 1) While STILL at S11b_prewrite_review, untracked post-close drift MUST be blocked!
            notes_p.write_text("# Notes\n\nUntracked edit while still at S11b.\n", encoding="utf-8")
            res_s11b_drift = revision_rounds_closed(Ctx(pipe, st, proj, pipe.stage("S11b_prewrite_review"), {}))
            self.assertFalse(res_s11b_drift.ok)
            self.assertIn("03_analysis/notes.md", res_s11b_drift.detail)

            # Restore S11b state -> S11b passes
            notes_p.write_text("# Notes\n\nS11b analysis notes.\n", encoding="utf-8")
            self.assertTrue(revision_rounds_closed(Ctx(pipe, st, proj, pipe.stage("S11b_prewrite_review"), {})).ok)

            # 2) Advance through S09, S13, S17 to S19_human_review: downstream stages legitimately update notes.md, claim_bindings.json, and library.json!
            st.data["current"] = "S19_human_review"
            st.save()
            notes_p.write_text("# Notes\n\nS13 updated Introduction/Discussion citation points [@ref2024].\n", encoding="utf-8")
            claims_p.write_text('{"schema_version":1,"claims":[{"path":"04_tables/main/Table_1.xlsx"},{"path":"07_manuscript/results.md"}]}\n', encoding="utf-8")
            lib_p.write_text('{"entries":[{"citekey":"comp2023"},{"citekey":"ref2024"}]}\n', encoding="utf-8")

            res_s19_ok = revision_rounds_closed(Ctx(pipe, st, proj, pipe.stage("S19_human_review"), {}))
            self.assertTrue(res_s19_ok.ok, msg=res_s19_ok.detail)

            # 3) If an S19 round (R002) closes and its file subsequently drifts while at S19, S19 MUST block it!
            full_p = proj / "07_manuscript/full_manuscript.md"
            full_p.write_text("# Abstract\n\nApproved text.\n", encoding="utf-8")
            r2_s19 = {
                "schema_version": 2,
                "round_id": "R002",
                "status": "complete",
                "review_stage": "S19_human_review",
                "baseline": {},
                "allowed_files": ["07_manuscript/full_manuscript.md"],
                "validation": {
                    "ok": True,
                    "input_signature": "sig-s19",
                    "results": [{"check": "manuscript_structure", "ok": True}],
                    "artifact_hashes": {"07_manuscript/full_manuscript.md": _sha256(full_p)},
                },
                "items": [{
                    "id": "R002-01",
                    "status": "done",
                    "validated_by": ["manuscript_structure"],
                    "changed_files": [{"path": "07_manuscript/full_manuscript.md", "sha256": _sha256(full_p)}],
                }],
            }
            (proj / ".wf/revisions/R002.json").write_text(json.dumps(r2_s19, indent=2), encoding="utf-8")
            self.assertTrue(revision_rounds_closed(Ctx(pipe, st, proj, pipe.stage("S19_human_review"), {})).ok)

            full_p.write_text("# Abstract\n\nTampered after R002 closure at S19.\n", encoding="utf-8")
            res_s19_drift = revision_rounds_closed(Ctx(pipe, st, proj, pipe.stage("S19_human_review"), {}))
            self.assertFalse(res_s19_drift.ok)
            self.assertIn("07_manuscript/full_manuscript.md", res_s19_drift.detail)
            full_p.write_text("# Abstract\n\nApproved text.\n", encoding="utf-8")

            # 4) Structural integrity of historical rounds is STILL enforced across checkpoints (tampering R001 validation.ok -> fails at S19)!
            r1_bad = json.loads((proj / ".wf/revisions/R001.json").read_text(encoding="utf-8"))
            r1_bad["validation"]["ok"] = False
            (proj / ".wf/revisions/R001.json").write_text(json.dumps(r1_bad, indent=2), encoding="utf-8")
            res_hist_bad = revision_rounds_closed(Ctx(pipe, st, proj, pipe.stage("S19_human_review"), {}))
            self.assertFalse(res_hist_bad.ok)
            self.assertIn("R001.json", res_hist_bad.detail)

    def test_22_universal_title_page_declarations_degrees_phone_and_metadata(self) -> None:
        """Universal Bug 13 verification: double-blind & selective non-blinded single-source title page with degrees, address+phone, declarations, custom labels/extra lines, and preserved counts."""
        from docx import Document
        from wfcore import authorblock

        def _write_docx_from_md(md_path: Path, docx_path: Path) -> None:
            doc = Document()
            for block in md_path.read_text(encoding="utf-8").split("\n\n"):
                line = block.strip()
                if not line:
                    continue
                if line.startswith("# "):
                    doc.add_heading(line[2:].strip(), level=1)
                else:
                    doc.add_paragraph(line)
            docx_path.parent.mkdir(parents=True, exist_ok=True)
            doc.save(docx_path)

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            for d in ("00_input", "07_manuscript", "08_submission/integration", "08_submission/bundle"):
                (proj / d).mkdir(parents=True, exist_ok=True)

            (proj / "07_manuscript/title.md").write_text(
                "# Longitudinal Cardiovascular Risk Stratification in Primary Care\n",
                encoding="utf-8",
            )
            author_payload = {
                "authors": [
                    {
                        "name": "Elena Rostova",
                        "degrees": "MD, PhD",
                        "affiliations": [1, 2],
                        "orcid": "0000-0002-1825-0097",
                    },
                    {
                        "name": "Marcus Vance",
                        "degrees": "MSc",
                        "affiliations": [1],
                        "orcid": None,
                        "orcid_absent_reason": "Co-author has not registered an ORCID identifier.",
                    },
                ],
                "affiliations": [
                    "Department of Epidemiology, Institute of Clinical Medicine, Zurich, Switzerland",
                    "Center for Preventive Cardiology, University Hospital, Zurich, Switzerland",
                ],
                "corresponding": {
                    "name": "Elena Rostova",
                    "address": "Department of Epidemiology, Ramistrasse 100, 8091 Zurich, Switzerland",
                    "phone": "+41-44-634-0000",
                    "email": "elena.rostova@example.org",
                },
                "running_title": "Cardiovascular Risk in Primary Care",
                "author_contributions": {
                    "Elena Rostova": ["Conceptualization", "Methodology", "Writing - original draft"],
                    "Marcus Vance": ["Formal analysis", "Writing - review & editing"],
                },
                "final_approval": "All authors read and approved the final manuscript.",
                "declarations_of_interest": "none.",
                "funding": "Swiss National Science Foundation (Grant 32003B_200000).",
                "ethics_approval": "Approved by the Cantonal Ethics Committee (KEK-ZH-2024-0108).",
                "title_page_extra": [{"label": "Social media summary", "value": " Multivariable risk stratification improves preventive uptake."}],
            }
            (proj / "00_input/author_info.json").write_text(json.dumps(author_payload, indent=2), encoding="utf-8")

            # --- Case A: Double-blind journal (anonymous main manuscript + full declaration title page + preserved counts) ---
            (proj / "08_submission/target_journal.json").write_text(
                json.dumps({
                    "journal": "Journal of Preventive Public Health",
                    "issn": "0000-1111",
                    "blinded_main_manuscript": True,
                    "guidelines_url": "https://example.org/guide",
                }),
                encoding="utf-8",
            )
            (proj / "08_submission/submission_requirements.json").write_text(
                json.dumps({"required_upload_roles": ["manuscript", "title_page", "cover_letter"]}),
                encoding="utf-8",
            )

            # Pre-seed dynamic count lines in title_page.md to ensure sync preserves them
            tp_md = proj / "08_submission/integration/title_page.md"
            tp_md.write_text("# Old\n\nWord count: 3,180\n\nNumber of references: 38\n", encoding="utf-8")

            authorblock.sync_title_page_markdown(proj)
            rendered_tp = tp_md.read_text(encoding="utf-8")
            self.assertIn("Elena Rostova, MD, PhD [1,2]*", rendered_tp)
            self.assertIn("Tel: +41-44-634-0000 (Email: elena.rostova@example.org)", rendered_tp)
            self.assertIn("Running title: Cardiovascular Risk in Primary Care", rendered_tp)
            self.assertIn("Author contributions: Elena Rostova: Conceptualization, Methodology, Writing - original draft", rendered_tp)
            self.assertIn("Author approval: All authors read and approved the final manuscript.", rendered_tp)
            self.assertIn("Declarations of interest: none.", rendered_tp)
            self.assertIn("Funding: Swiss National Science Foundation", rendered_tp)
            self.assertIn("Ethical approval: Approved by the Cantonal Ethics Committee", rendered_tp)
            self.assertIn("Word count: 3,180", rendered_tp)
            self.assertIn("Number of references: 38", rendered_tp)

            # Build anonymous manuscript.docx and full title_page.docx
            ms_docx = proj / "08_submission/bundle/manuscript.docx"
            tp_docx = proj / "08_submission/bundle/title_page.docx"
            doc_ms = Document()
            doc_ms.add_heading("Longitudinal Cardiovascular Risk Stratification in Primary Care", level=1)
            doc_ms.add_heading("Abstract", level=1)
            doc_ms.add_paragraph("Anonymous double-blind abstract text.")
            doc_ms.core_properties.author = ""
            doc_ms.core_properties.last_modified_by = ""
            doc_ms.save(ms_docx)
            _write_docx_from_md(tp_md, tp_docx)

            (proj / "08_submission/bundle/manifest.json").write_text(
                json.dumps({
                    "items": [
                        {"role": "manuscript", "file": "08_submission/bundle/manuscript.docx", "upload": True},
                        {"role": "title_page", "file": "08_submission/bundle/title_page.docx", "upload": True},
                    ]
                }),
                encoding="utf-8",
            )
            self.assertEqual(authorblock.verify_author_placement(proj, "S23_package"), [])

            # Tampering with declaration text in title_page.md MUST trigger single-source divergence!
            tp_md.write_text(rendered_tp.replace("Declarations of interest: none.", "Declarations of interest: paid consultant."), encoding="utf-8")
            errs_tamper = authorblock.verify_author_placement(proj, "S23_package")
            self.assertTrue(any("diverges from single-source" in e for e in errs_tamper), msg=errs_tamper)

            # --- Case B: Non-blinded journal with separate title page & selective custom-labelled statements ---
            (proj / "08_submission/guidelines_extract.md").write_text(
                "Source: https://example.org/guide\nUpload a separate Title Page containing author details and Disclosures.\n",
                encoding="utf-8",
            )
            (proj / "08_submission/target_journal.json").write_text(
                json.dumps({
                    "journal": "Annals of Clinical Practice",
                    "issn": "0000-2222",
                    "blinded_main_manuscript": False,
                    "guidelines_url": "https://example.org/guide",
                    "title_page_statements": ["conflicts", "funding"],
                    "title_page_labels": {"conflicts": "Disclosures"},
                }),
                encoding="utf-8",
            )
            (proj / "08_submission/submission_requirements.json").write_text(
                json.dumps({
                    "required_upload_roles": ["manuscript", "title_page"],
                    "separate_title_page": {
                        "status": "required",
                        "source": "https://example.org/guide",
                        "locator": "Submission items",
                        "quote": "Upload a separate Title Page containing author details and Disclosures.",
                    },
                }),
                encoding="utf-8",
            )
            authorblock.sync_title_page_markdown(proj)
            tp_nb_text = tp_md.read_text(encoding="utf-8")
            self.assertIn("Disclosures: none.", tp_nb_text)
            self.assertIn("Funding: Swiss National Science Foundation", tp_nb_text)
            self.assertNotIn("Ethical approval:", tp_nb_text)

            # Non-blinded manuscript.docx carries ONLY core author lines before Abstract, while title_page.docx carries core + selected declarations
            doc_ms2 = Document()
            doc_ms2.add_heading("Longitudinal Cardiovascular Risk Stratification in Primary Care", level=1)
            for core_line in authorblock.render_author_lines(proj):
                doc_ms2.add_paragraph(core_line)
            doc_ms2.add_heading("Abstract", level=1)
            doc_ms2.add_paragraph("Non-blinded abstract text.")
            doc_ms2.save(ms_docx)
            _write_docx_from_md(tp_md, tp_docx)
            self.assertEqual(authorblock.verify_author_placement(proj, "S23_package"), [])

    def test_23_word_table_cantsplit_and_csl_receipt_content_digest(self) -> None:
        """Universal Bug 14 verification: native <w:cantSplit/> on all Word three-line table rows + guidelinerules CSL/template content_digest parity after layout repair."""
        from docx import Document
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from manuscript.build_docx import normalize_docx
        from tables.threeline import write_table
        from test_source_aligned import DEFAULT_STYLE
        from wfcore import buildproof, guidelinerules, guides, journalcontext as jc, wordtables
        from wfcore.state import State

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            for d in ("04_tables/main", "08_submission/bundle", "08_submission/cache/csl", ".wf"):
                (proj / d).mkdir(parents=True, exist_ok=True)
            State(proj).create("medpaper", "1.32.0", "S20_journal")

            # 1) Verify wordtables.append_tables emits <w:cantSplit/> on EVERY table row (header + body)
            xlsx_p = proj / "04_tables/main/Table_1.xlsx"
            write_table(
                xlsx_p,
                sheet="Table 1",
                title="Table 1. Baseline clinical characteristics.",
                header=["Characteristic", "Overall cohort (n = 420)"],
                rows=[
                    ["Age, mean (SD), years", "61.8 (9.4)"],
                    ["Female sex, n (%)", "214 (51.0%)"],
                    ["Hypertension, n (%)", "168 (40.0%)"],
                ],
                footnotes=["Abbreviations: SD, standard deviation."],
            )
            entries = [{
                "id": "Table 1",
                "file": "04_tables/main/Table_1.xlsx",
                "sheet": "Table 1",
                "orientation": "portrait",
            }]
            style = {**DEFAULT_STYLE, "page_numbers": False}
            ms_docx = proj / "08_submission/bundle/manuscript.docx"
            doc = Document()
            doc.add_heading("Title", level=1)
            doc.add_paragraph("Body paragraph citing [1].")
            wordtables.append_tables(doc, proj, entries, style)
            doc.save(ms_docx)
            normalize_docx(ms_docx, style, "manuscript")

            reloaded = Document(ms_docx)
            self.assertEqual(len(reloaded.tables), 1)
            tbl = reloaded.tables[0]
            self.assertGreaterEqual(len(tbl.rows), 4)
            for idx, row in enumerate(tbl.rows):
                tr_pr = row._tr.find(qn("w:trPr"))
                self.assertIsNotNone(tr_pr, msg=f"Row {idx} missing w:trPr")
                self.assertIsNotNone(tr_pr.find(qn("w:cantSplit")), msg=f"Row {idx} missing <w:cantSplit/>")
            # Header row also retains <w:tblHeader/>
            self.assertIsNotNone(tbl.rows[0]._tr.find(qn("w:trPr")).find(qn("w:tblHeader")))

            # 2) Verify guidelinerules CSL/template checks accept layout-repaired DOCX with identical content_digest, and reject text edits
            guide_url = "https://example.org/instructions"
            guide_text = (
                "Synthetic Journal author instructions for Original research.\n"
                "Format references in AMA style. Use the official Word template.\n"
            )
            saved_docx_bytes = ms_docx.read_bytes()
            with mock.patch("wfcore.scientificfreeze.verify", return_value=(True, [], {"freeze_id": "SCI_1"})):
                jc.begin(proj, {
                    "journal": "Test Medical Journal",
                    "issn": "1234-5678",
                    "article_type": "Original research",
                    "submission_stage": "initial",
                    "guidelines_url": guide_url,
                })
            for d in ("08_submission/bundle", "08_submission/cache/csl"):
                (proj / d).mkdir(parents=True, exist_ok=True)
            ms_docx.write_bytes(saved_docx_bytes)
            csl_file = proj / "08_submission/cache/csl/ama.csl"
            csl_file.write_text("<style xmlns='http://purl.org/net/xbiblio/csl'/>\n", encoding="utf-8")
            tpl_file = proj / "08_submission/cache/template.docx"
            Document().save(tpl_file)
            md_src = proj / "08_submission/integration_ms.md"
            md_src.write_text("# Title\n\nBody paragraph citing [1].\n", encoding="utf-8")

            with mock.patch("wfcore.guides.download", return_value=(guide_text.encode("utf-8"), guide_url, "text/plain")):
                src_rec = guides.capture(proj, guide_url, mode="http")

            ctx_doc = jc.current(proj)
            ctx_doc.setdefault("assets", {})["csl:ama"] = {
                "file": "08_submission/cache/csl/ama.csl",
                "sha256": jc._sha256(csl_file),
            }
            ctx_doc["assets"]["template:official"] = {
                "file": "08_submission/cache/template.docx",
                "sha256": jc._sha256(tpl_file),
            }
            (proj / jc.CONTEXT).write_text(json.dumps(ctx_doc, indent=2), encoding="utf-8")

            rows = []
            for topic in sorted(guidelinerules.TOPICS):
                row = {
                    "id": topic,
                    "topic": topic,
                    "status": "unspecified",
                    "source_id": src_rec["id"],
                    "locator": "Instructions",
                    "quote": "Synthetic Journal author instructions for Original research.",
                    "reason": "Synthetic controlled test fixture.",
                }
                if topic == "references":
                    row = {
                        "id": "references.ama_csl",
                        "topic": "references",
                        "status": "required",
                        "source_id": src_rec["id"],
                        "locator": "References section",
                        "quote": "Format references in AMA style.",
                        "check": {"type": "csl", "path": "08_submission/cache/csl/ama.csl", "roles": ["manuscript"]},
                    }
                elif topic == "layout":
                    row = {
                        "id": "layout.template",
                        "topic": "layout",
                        "status": "required",
                        "source_id": src_rec["id"],
                        "locator": "Layout section",
                        "quote": "Use the official Word template.",
                        "check": {"type": "template", "path": "08_submission/cache/template.docx", "roles": ["manuscript"]},
                    }
                rows.append(row)

            (proj / jc.REQUIREMENTS).write_text(
                json.dumps({
                    "article_type": "Original research",
                    "required_upload_roles": ["manuscript"],
                    "guide_rules": rows,
                }, indent=2),
                encoding="utf-8",
            )
            (proj / "08_submission/docx_style.json").write_text(json.dumps(style, indent=2), encoding="utf-8")
            (proj / "08_submission/guidelines_extract.md").write_text(guide_text, encoding="utf-8")
            jc.seal(proj)
            (proj / "08_submission/bundle/manifest.json").write_text(
                json.dumps({"items": [{"role": "manuscript", "file": "08_submission/bundle/manuscript.docx", "upload": True}]}),
                encoding="utf-8",
            )

            # Record build receipt using the official CSL and template
            orig_receipt = buildproof.record(
                proj,
                ms_docx,
                [md_src, csl_file, tpl_file],
                entrypoints=[md_src],
                tool="tools/manuscript/build_docx.py",
                parameters={"kind": "manuscript", "csl": str(csl_file), "reference_doc": str(tpl_file)},
            )

            # Mutate ONLY layout XML inside manuscript.docx (changing binary sha256 while preserving visible content_digest!)
            doc_layout = Document(ms_docx)
            p_pr = doc_layout.paragraphs[1]._p.get_or_add_pPr()
            p_pr.append(OxmlElement("w:widowControl"))
            doc_layout.save(ms_docx)

            self.assertNotEqual(orig_receipt["sha256"], jc._sha256(ms_docx))
            self.assertEqual(orig_receipt["content_sha256"], buildproof.content_digest(ms_docx))

            measured_ok = guidelinerules.measure(proj, {})
            csl_res = next(r for r in measured_ok if r["rule_id"] == "references.ama_csl")
            tpl_res = next(r for r in measured_ok if r["rule_id"] == "layout.template")
            self.assertEqual(csl_res["status"], "PASS", msg=csl_res)
            self.assertEqual(tpl_res["status"], "PASS", msg=tpl_res)

            # Negative guard: altering visible text in manuscript.docx without rebuilding MUST fail both!
            doc_tamper = Document(ms_docx)
            doc_tamper.add_paragraph("Unrebuilt post-hoc sentence.")
            doc_tamper.save(ms_docx)
            measured_bad = guidelinerules.measure(proj, {})
            csl_bad = next(r for r in measured_bad if r["rule_id"] == "references.ama_csl")
            tpl_bad = next(r for r in measured_bad if r["rule_id"] == "layout.template")
            self.assertEqual(csl_bad["status"], "FAIL")
            self.assertEqual(tpl_bad["status"], "FAIL")

    def test_24_s24_admin_author_info_and_declarations_across_blinded_and_nonblinded(self) -> None:
        """Universal Bug 15 verification: S24 author_info.json + administrative phones/postal/grants/negations in double-blind title_page, non-blinded manuscript, and cover_letter."""
        from wfcore import authorblock, presentationdelta as delta, registry, revision
        from wfcore.checks import Ctx, get as get_check, load_all
        from wfcore.packagefreeze import _sha256
        from wfcore.state import State

        load_all()
        pipe = registry.load()

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            for d in (
                "00_input",
                "01_protocol",
                "03_analysis/results",
                "06_refs",
                "07_manuscript",
                "08_submission/integration/prepolish",
                "08_submission/bundle",
                ".wf",
            ):
                (proj / d).mkdir(parents=True, exist_ok=True)
            state = State(proj).create("medpaper", "1.32.0", "S24_package_human_review")
            (proj / "03_analysis/results/summary.json").write_text(
                json.dumps({"cohort_n": 500, "primary_or": 1.85, "p_val": 0.002}),
                encoding="utf-8",
            )
            (proj / "06_refs/refs.bib").write_text(
                "@article{smith2024,\n  author={Smith, A.},\n  year={2024}\n}\n",
                encoding="utf-8",
            )
            (proj / "07_manuscript/title.md").write_text(
                "# Longitudinal Cohort Outcome Study\n",
                encoding="utf-8",
            )
            (proj / "07_manuscript/results.md").write_text(
                "# Results\n\nRisk increased across 500 participants (OR 1.85, P = 0.002) [@smith2024].\n",
                encoding="utf-8",
            )
            (proj / "07_manuscript/claim_bindings.json").write_text(
                json.dumps({"claims": [], "tables": [], "figure_annotations": []}),
                encoding="utf-8",
            )

            # --- Part A: Double-blind mode (author_info.json + title_page.md + prepolish/title_page.md + statements.md + cover_letter.md) ---
            (proj / "08_submission/target_journal.json").write_text(
                json.dumps({"journal": "Synthetic Blinded Journal", "issn": "1111-2222", "blinded_main_manuscript": True}),
                encoding="utf-8",
            )
            (proj / "08_submission/submission_requirements.json").write_text(
                json.dumps({"required_upload_roles": ["manuscript", "title_page", "cover_letter"]}),
                encoding="utf-8",
            )
            init_authors = {
                "authors": [{
                    "name": "Alex Morgan",
                    "affiliations": [1],
                    "orcid": "0000-0001-2345-6789",
                }],
                "affiliations": [
                    "Department of Medicine, General Hospital, Metropolis",
                ],
                "corresponding": {
                    "name": "Alex Morgan",
                    "email": "alex.morgan@example.org",
                    "address": "Department of Medicine, General Hospital",
                },
            }
            (proj / "00_input/author_info.json").write_text(json.dumps(init_authors, indent=2), encoding="utf-8")
            tp_md = proj / "08_submission/integration/title_page.md"
            tp_md.write_text(
                authorblock.render_title_page_markdown(proj) + "\nWord count: 3,410 words\n\nNumber of references: 45\n",
                encoding="utf-8",
            )
            pre_tp_md = proj / "08_submission/integration/prepolish/title_page.md"
            pre_tp_md.write_text(tp_md.read_text(encoding="utf-8"), encoding="utf-8")
            stmt_md = proj / "08_submission/integration/statements.md"
            stmt_md.write_text("# Statements\n\nFunding statement pending.\n", encoding="utf-8")
            cover_md = proj / "08_submission/cover_letter.md"
            cover_md.write_text(
                "# Dear Editor\n\nWe submit our cohort study of 500 participants (OR 1.85).\n\nSincerely,\nAlex Morgan\n",
                encoding="utf-8",
            )

            base_a = revision.snapshot(proj)
            pres_base_a = delta.snapshot(proj, base_a)
            self.assertIn("08_submission/cover_letter.md", pres_base_a)
            rev_a = {
                "schema_version": 2,
                "round_id": "R007",
                "status": "active",
                "review_stage": "S24_package_human_review",
                "presentation_candidate": True,
                "baseline": base_a,
                "presentation_baseline": pres_base_a,
            }

            # Author supplies degrees, 2nd affiliation, postal address, international phone, and standard negations in funding/ethics/COI
            updated_authors = {
                "authors": [
                    {
                        "name": "Alex Morgan",
                        "degrees": ["MD", "PhD"],
                        "affiliations": [1, 2],
                        "orcid": "0000-0001-2345-6789",
                    },
                    {
                        "name": "Jordan Taylor",
                        "degrees": "MSc",
                        "affiliations": [2],
                        "orcid": "0000-0002-9876-5432",
                    },
                ],
                "affiliations": [
                    "Department of Medicine, General Hospital, Metropolis 100875",
                    "Institute of Clinical Epidemiology, University Medical Center, Metropolis 100876",
                ],
                "corresponding": {
                    "name": "Alex Morgan",
                    "email": "alex.morgan@example.org",
                    "address": "No. 19 Academic Avenue, District B, Metropolis 100875",
                    "phone": "+8615806030183",
                },
                "funding": "This research did not receive any specific grant from funding agencies in the public, commercial, or not-for-profit sectors.",
                "ethics_approval": "Approved by the Institutional Review Board (IRB-2026-0412); secondary analysis required no additional written consent.",
                "declarations_of_interest": "The authors declare no competing interests without external commercial sponsorship.",
            }
            (proj / "00_input/author_info.json").write_text(json.dumps(updated_authors, indent=2), encoding="utf-8")
            authorblock.sync_title_page_markdown(proj)
            pre_tp_md.write_text(tp_md.read_text(encoding="utf-8"), encoding="utf-8")
            stmt_md.write_text(
                "# Statements\n\n"
                f"Funding: {updated_authors['funding']}\n\n"
                f"Ethical approval: {updated_authors['ethics_approval']}\n\n"
                f"Declarations of interest: {updated_authors['declarations_of_interest']}\n",
                encoding="utf-8",
            )
            cover_md.write_text(
                "# Dear Editor\n\n"
                "We submit our cohort study of 500 participants (OR 1.85). "
                "This manuscript has not been published previously and is not under consideration elsewhere. "
                "The authors declare no conflicts of interest.\n\n"
                "Corresponding author: Alex Morgan, MD, PhD; No. 19 Academic Avenue, District B, Metropolis 100875; Tel: +8615806030183.\n",
                encoding="utf-8",
            )

            res_a = delta.classify(proj, rev_a)
            self.assertEqual(res_a["class"], "needs_executor_meaning_review", msg=res_a)
            self.assertIn("08_submission/cover_letter.md", res_a["needs_review"])

            rev_a["meaning_review"] = {
                "verdict": "UNCHANGED_SCIENCE",
                "files": {r: _sha256(proj / r) for r in res_a["needs_review"]},
                "baseline": {r: pres_base_a[r]["sha256"] for r in res_a["needs_review"]},
                "population_comparison": "Cohort size (500 participants) and eligibility remain 100% identical to frozen S19 master.",
                "endpoints_time_units": "Endpoint definitions, follow-up window, and units are completely untouched.",
                "direction_negation_uncertainty": "Added only administrative funding/ethics/COI standard negations; OR 1.85 direction unchanged.",
                "methods_claims": "No statistical model, covariate, or methodological claim was altered.",
                "rendered_displays": "Updated administrative author degrees, postal address, telephone, and declarations only.",
            }
            self.assertEqual(delta.classify(proj, rev_a)["class"], "presentation")

            # Negative guard A1: sneaking an ungrounded clinical statistic (9876) into title_page.md MUST be 'scientific'
            good_tp = tp_md.read_text(encoding="utf-8")
            tp_md.write_text(good_tp + "\nPost-hoc subgroup of 9876 patients showed benefit.\n", encoding="utf-8")
            self.assertEqual(delta.classify(proj, rev_a)["class"], "scientific")
            tp_md.write_text(good_tp, encoding="utf-8")

            # --- Part B: Non-blinded (single-blind) mode: author block & Declarations live directly inside full_manuscript.md ---
            from manuscript import sync_claims
            (proj / "03_analysis/results/summary.json").write_text(
                json.dumps({
                    "primary_or": {
                        "context": {
                            "outcome": " Incident event",
                            "population": "Adult cohort",
                            "comparison": "Exposed vs unexposed",
                            "model": "Logistic regression",
                            "timepoint": "24 months",
                            "unit": "Odds ratio",
                            "denominator": "500 participants",
                        },
                        "values": {"cohort_n": 500, "or": 1.85, "p": 0.002},
                    }
                }),
                encoding="utf-8",
            )
            self.assertEqual(sync_claims.main(["--project", str(proj), "--bootstrap-facts"]), 0)
            (proj / "08_submission/integration/claim_bindings.json").write_text(
                json.dumps({"schema_version": 1, "claims": [], "tables": [], "figure_annotations": []}),
                encoding="utf-8",
            )
            (proj / "08_submission/target_journal.json").write_text(
                json.dumps({"journal": "Synthetic Non-Blinded Journal", "issn": "3333-4444", "blinded_main_manuscript": False}),
                encoding="utf-8",
            )
            full_ms = proj / "08_submission/integration/full_manuscript.md"
            full_ms.write_text(
                "# Longitudinal Cohort Outcome Study\n\n"
                "Alex Morgan [1]*\n\n"
                "1 Department of Medicine, General Hospital\n\n"
                "Corresponding author: Alex Morgan (Email: alex.morgan@example.org)\n\n"
                "# Abstract\n\nQualitative cohort overview.\n\n"
                "# Results\n\nRisk increased qualitatively across the adult cohort [@smith2024].\n\n"
                "# Declarations and Statements\n\nCompeting interests: None declared.\n",
                encoding="utf-8",
            )
            base_b = revision.snapshot(proj)
            pres_base_b = delta.snapshot(proj, base_b)
            rev_b = {
                "schema_version": 2,
                "round_id": "R008",
                "status": "active",
                "review_stage": "S24_package_human_review",
                "presentation_candidate": True,
                "baseline": base_b,
                "presentation_baseline": pres_base_b,
            }

            updated_authors["funding"] = "Supported by National Science Foundation Grant No. 82370001; sponsors had no role in study design."
            updated_authors["corresponding"]["phone"] = "+16175550199"
            (proj / "00_input/author_info.json").write_text(json.dumps(updated_authors, indent=2), encoding="utf-8")
            rendered_front = "\n\n".join(authorblock.render_author_lines(proj))
            full_ms.write_text(
                f"# Longitudinal Cohort Outcome Study\n\n{rendered_front}\n\n"
                "# Abstract\n\nQualitative cohort overview.\n\n"
                "# Results\n\nRisk increased qualitatively across the adult cohort [@smith2024].\n\n"
                "# Declarations and Statements\n\n"
                f"Funding: {updated_authors['funding']}\n\n"
                f"Ethical approval: {updated_authors['ethics_approval']}\n\n"
                f"Competing interests: {updated_authors['declarations_of_interest']}\n",
                encoding="utf-8",
            )

            # S22 numbers_have_provenance on non-blinded full_manuscript.md must pass cleanly (admin phone/postal/affiliation/grant scrubbed in admin zones)
            num_ctx = Ctx(pipe, state, proj, pipe.stage("S22_polish"), {"path": "08_submission/integration/full_manuscript.md"})
            num_res = get_check("numbers_have_provenance")(num_ctx)
            self.assertTrue(num_res.ok, msg=num_res.detail)

            res_b = delta.classify(proj, rev_b)
            self.assertEqual(res_b["class"], "needs_executor_meaning_review", msg=res_b)
            rev_b["meaning_review"] = {
                "verdict": "UNCHANGED_SCIENCE",
                "files": {r: _sha256(proj / r) for r in res_b["needs_review"]},
                "baseline": {r: pres_base_b[r]["sha256"] for r in res_b["needs_review"]},
                "population_comparison": "Same 500-participant cohort and baseline structure as frozen S19 master.",
                "endpoints_time_units": "Primary outcome OR 1.85 (P = 0.002) and timepoints unchanged.",
                "direction_negation_uncertainty": "Added administrative sponsor/COI disclaimers in Declarations section only.",
                "methods_claims": "Methods and analytical claims are untouched.",
                "rendered_displays": "Updated page-1 author block (degrees, postal code, phone) and Declarations only.",
            }
            self.assertEqual(delta.classify(proj, rev_b)["class"], "presentation")

            # Negative guard B1: Grant number 82370001 leaked into # Results MUST NOT be waived by admin_scrub!
            good_full = full_ms.read_text(encoding="utf-8")
            full_ms.write_text(
                good_full.replace("# Results\n\n", "# Results\n\nSample of 82370001 records was analyzed. "),
                encoding="utf-8",
            )
            self.assertFalse(get_check("numbers_have_provenance")(num_ctx).ok)
            self.assertEqual(delta.classify(proj, rev_b)["class"], "scientific")
            full_ms.write_text(good_full, encoding="utf-8")

            # Negative guard B2: touching frozen S19 07_manuscript/results.md negation MUST be hard-blocked as 'scientific'
            (proj / "07_manuscript/results.md").write_text(
                "# Results\n\nRisk did not increase across 500 participants (OR 1.85, P = 0.002) [@smith2024].\n",
                encoding="utf-8",
            )
            self.assertEqual(delta.classify(proj, rev_b)["class"], "scientific")

    def test_25_journal_package_folder_main_legend_pagebreak_and_unified_supp_figures(self) -> None:
        """Verify: (1) journal-named live submission folder, (2) main DOCX Figure legends on new page & free of supp legends, (3) all supp figures + legends in one DOCX or PDF."""
        import zipfile
        from xml.etree import ElementTree as ET
        from docx import Document
        from figures import build_supp_figures
        from manuscript import assemble, build_docx
        from PIL import Image
        from test_source_aligned import DEFAULT_STYLE
        from wfcore import figurelegends, packagecontent, packagefreeze, registry, submissionlayout
        from wfcore.checks import Ctx, get as get_check, load_all
        from wfcore.state import State

        load_all()
        pipe = registry.load()

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            for d in (
                "00_input",
                "01_protocol",
                "04_tables/main",
                "05_figures/out",
                "06_refs",
                "07_manuscript",
                "08_submission/integration",
                "08_submission/bundle",
                "08_submission/evidence",
                ".wf",
            ):
                (proj / d).mkdir(parents=True, exist_ok=True)
            state = State(proj).create("medpaper", "1.32.0", "S23_package")

            # Create synthetic main figure and 2 supplementary figures
            Image.new("RGB", (900, 600), (240, 245, 250)).save(proj / "05_figures/out/Figure_1.png")
            Image.new("RGB", (900, 620), (245, 250, 240)).save(proj / "05_figures/out/Figure_S1.png")
            Image.new("RGB", (900, 580), (250, 245, 240)).save(proj / "05_figures/out/Figure_S2.png")

            plan_doc = {
                "main_figures": [{"id": "Figure 1", "file": "05_figures/out/Figure_1.png"}],
                "main_tables": [],
                "supp_figures": [
                    {"id": "Figure S1", "file": "05_figures/out/Figure_S1.png"},
                    {"id": "Figure S2", "file": "05_figures/out/Figure_S2.png"},
                ],
                "supp_tables": [],
            }
            (proj / "01_protocol/artifact_plan.json").write_text(json.dumps(plan_doc, indent=2), encoding="utf-8")
            (proj / "08_submission/integration/artifact_plan.json").write_text(json.dumps(plan_doc, indent=2), encoding="utf-8")

            # 05_figures/legends.md holds BOTH main and supplementary legends
            (proj / "05_figures/legends.md").write_text(
                "# Figure legends\n\n"
                "## Figure 1.\n"
                "Primary cumulative incidence curves across baseline clinical risk strata over 36 months.\n\n"
                "## Figure S1.\n"
                "Directed acyclic graph and cohort selection flow across participating clinical centers.\n\n"
                "## Figure S2.\n"
                "Restricted cubic spline dose-response sensitivity curves across alternative exposure cutoffs.\n",
                encoding="utf-8",
            )
            (proj / "07_manuscript/title.md").write_text("# Prospective Risk Stratification in Outpatient Care\n", encoding="utf-8")
            (proj / "07_manuscript/abstract.md").write_text("# Abstract\n\nStructured clinical cohort summary.\n", encoding="utf-8")
            (proj / "07_manuscript/keywords.md").write_text("Keywords: epidemiology, cohort, risk stratification, prognosis\n", encoding="utf-8")
            (proj / "07_manuscript/introduction.md").write_text("# Introduction\n\nClinical context [@smith2024].\n", encoding="utf-8")
            (proj / "07_manuscript/methods.md").write_text("# Methods\n\nCohort protocol [@smith2024].\n", encoding="utf-8")
            (proj / "07_manuscript/results.md").write_text("# Results\n\nPrimary findings are shown in Figure 1, Figure S1, and Figure S2.\n", encoding="utf-8")
            (proj / "07_manuscript/discussion.md").write_text("# Discussion\n\nClinical implications [@smith2024].\n", encoding="utf-8")
            (proj / "06_refs/refs.bib").write_text(
                "@article{smith2024,\n  author={Smith, A.},\n  title={Cohort methods},\n  journal={Med J},\n  year={2024}\n}\n",
                encoding="utf-8",
            )

            # --- Requirement 2A: assemble.py keeps ONLY main Figure 1 in full_manuscript.md (strips Figure S1 & S2) ---
            assembled_md = assemble.assemble(proj)
            (proj / "07_manuscript/full_manuscript.md").write_text(assembled_md, encoding="utf-8")
            self.assertIn("## Figure 1.", assembled_md)
            self.assertNotIn("Figure S1.", assembled_md)
            self.assertNotIn("Directed acyclic graph", assembled_md)
            ms_struct_ok = get_check("manuscript_structure")(Ctx(pipe, state, proj, pipe.stage("S17_assemble"), {"path": "07_manuscript/full_manuscript.md"}))
            self.assertTrue(ms_struct_ok.ok, msg=ms_struct_ok.detail)

            # Negative guard 2A: leaking Figure S1 into main manuscript '# Figure legends' MUST fail manuscript_structure!
            leaked_md = assembled_md + "\n## Figure S1.\nDirected acyclic graph and cohort selection flow across participating clinical centers.\n"
            (proj / "07_manuscript/full_manuscript.md").write_text(leaked_md, encoding="utf-8")
            ms_struct_bad = get_check("manuscript_structure")(Ctx(pipe, state, proj, pipe.stage("S17_assemble"), {"path": "07_manuscript/full_manuscript.md"}))
            self.assertFalse(ms_struct_bad.ok)
            self.assertIn("supplementary figure legend", ms_struct_bad.detail)
            (proj / "07_manuscript/full_manuscript.md").write_text(assembled_md, encoding="utf-8")
            (proj / "08_submission/integration/full_manuscript.md").write_text(assembled_md, encoding="utf-8")

            # --- Requirement 2B: build_docx.py puts '# Figure legends' on a NEW PAGE in manuscript.docx ---
            (proj / "08_submission/target_journal.json").write_text(
                json.dumps({
                    "journal": "Journal of Translational Clinical Medicine",
                    "issn": "1234-5678",
                    "blinded_main_manuscript": True,
                }),
                encoding="utf-8",
            )
            style_cfg = {
                **DEFAULT_STYLE,
                "source": "Journal of Translational Clinical Medicine author instructions",
                "fallbacks": [],
            }
            style_path = proj / "08_submission/docx_style.json"
            style_path.write_text(json.dumps(style_cfg, indent=2), encoding="utf-8")
            ms_docx = proj / "08_submission/bundle/manuscript.docx"

            old_env = os.environ.get("MEDPAPER_PROJECT")
            os.environ["MEDPAPER_PROJECT"] = str(proj)
            try:
                rc_ms = build_docx.main([
                    "build",
                    "--kind", "manuscript",
                    "--input", str(proj / "08_submission/integration/full_manuscript.md"),
                    "--output", str(ms_docx),
                    "--style-config", str(style_path),
                    "--bibliography", str(proj / "06_refs/refs.bib"),
                    "--csl", "vancouver",
                ])
                self.assertEqual(rc_ms, 0)
                with zipfile.ZipFile(ms_docx) as zf:
                    root_xml = ET.fromstring(zf.read("word/document.xml"))
                self.assertTrue(figurelegends.docx_figure_legends_starts_on_new_page(root_xml, proj))

                # Negative guard 2B: stripping the page break before Figure legends MUST fail audit_docx!
                no_brk_docx = proj / "08_submission/bundle/no_break_ms.docx"
                doc_nb = Document(ms_docx)
                for p in doc_nb.paragraphs:
                    for br in list(p._p.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}br")):
                        br.getparent().remove(br)
                doc_nb.save(no_brk_docx)
                nb_probs = build_docx.audit_docx(no_brk_docx, build_docx.load_style(style_path), "manuscript", ["Figure 1"], 300)
                self.assertTrue(any("Figure legends must start on a new page" in x for x in nb_probs), msg=nb_probs)
                no_brk_docx.unlink()

                # --- Requirement 3: All supplementary figures + legends compiled into ONE DOCX or ONE PDF ---
                supp_docx = proj / "08_submission/bundle/Supplemental_File_1_Supplementary_Figures.docx"
                self.assertEqual(
                    build_supp_figures.main([
                        "--project", str(proj),
                        "--output", str(supp_docx),
                        "--style-config", str(style_path),
                    ]),
                    0,
                )
                shutil.copy2(proj / "05_figures/out/Figure_1.png", proj / "08_submission/bundle/Figure_1.png")

                # Manifest with DOCX unified supplementary figures
                manifest_docx = {
                    "items": [
                        {
                            "role": "manuscript",
                            "file": "08_submission/bundle/manuscript.docx",
                            "source_files": ["08_submission/integration/full_manuscript.md"],
                            "required_by": "Guide > Main manuscript",
                            "upload": True,
                        },
                        {
                            "role": "figure",
                            "file": "08_submission/bundle/Figure_1.png",
                            "source_files": ["05_figures/out/Figure_1.png"],
                            "required_by": "Guide > Main figures",
                            "upload": True,
                        },
                        {
                            "role": "supplementary_figures",
                            "file": "08_submission/bundle/Supplemental_File_1_Supplementary_Figures.docx",
                            "source_files": ["05_figures/out/Figure_S1.png", "05_figures/out/Figure_S2.png", "05_figures/legends.md"],
                            "required_by": "Guide > Supplemental files",
                            "upload": True,
                        },
                    ]
                }
                (proj / "08_submission/bundle/manifest.json").write_text(json.dumps(manifest_docx, indent=2), encoding="utf-8")
                self.assertEqual(submissionlayout.verify_display_placement(proj, "S23_package"), [])

                # Also verify ONE unified PDF format works and passes verify_display_placement!
                supp_pdf = proj / "08_submission/bundle/Supplemental_File_1_Supplementary_Figures.pdf"
                self.assertEqual(
                    build_supp_figures.main([
                        "--project", str(proj),
                        "--output", str(supp_pdf),
                        "--format", "pdf",
                        "--style-config", str(style_path),
                    ]),
                    0,
                )
                manifest_pdf = json.loads(json.dumps(manifest_docx))
                manifest_pdf["items"][2]["file"] = "08_submission/bundle/Supplemental_File_1_Supplementary_Figures.pdf"
                (proj / "08_submission/bundle/manifest.json").write_text(json.dumps(manifest_pdf, indent=2), encoding="utf-8")
                self.assertEqual(submissionlayout.verify_display_placement(proj, "S23_package"), [])

                # Negative guard 3A: splitting supplementary figures into 2 separate files MUST fail!
                split_manifest = json.loads(json.dumps(manifest_docx))
                split_manifest["items"][2] = {
                    "role": "supplementary_figures",
                    "file": "08_submission/bundle/Supplemental_File_1_Figure_S1.pdf",
                    "upload": True,
                }
                split_manifest["items"].append({
                    "role": "supplementary_figures",
                    "file": "08_submission/bundle/Supplemental_File_2_Figure_S2.pdf",
                    "upload": True,
                })
                self.assertTrue(
                    any("ONE .docx or .pdf file" in e for e in submissionlayout.verify_supplementary_figures_package(proj, split_manifest))
                )

                # Negative guard 3B: supplementary figures DOCX missing Figure S2 legend MUST fail!
                incomplete_docx = proj / "08_submission/bundle/Supplemental_File_1_Incomplete_Supp_Figures.docx"
                inc_doc = Document(supp_docx)
                for p in inc_doc.paragraphs:
                    if "Figure S2" in p.text:
                        p.text = ""
                inc_doc.save(incomplete_docx)
                inc_manifest = json.loads(json.dumps(manifest_docx))
                inc_manifest["items"][2]["file"] = "08_submission/bundle/Supplemental_File_1_Incomplete_Supp_Figures.docx"
                self.assertTrue(
                    any("Figure S2" in e for e in submissionlayout.verify_supplementary_figures_package(proj, inc_manifest))
                )
                incomplete_docx.unlink()
                supp_pdf.unlink()

                # Restore clean DOCX manifest and verify Requirement 1: Journal-named folder in 08_submission/<Journal Name>/
                (proj / "08_submission/bundle/manifest.json").write_text(json.dumps(manifest_docx, indent=2), encoding="utf-8")
                (proj / "08_submission/guidelines_extract.md").write_text("Official guide.\n", encoding="utf-8")
                (proj / "08_submission/submission_qc.md").write_text("# Rendered files inspected\nOK\n", encoding="utf-8")

                packagecontent.write_baseline(proj, replace=True)
                journal_folder = proj / "08_submission/Journal of Translational Clinical Medicine"
                self.assertTrue(journal_folder.is_dir())
                expected_names = {
                    "manuscript.docx",
                    "Figure_1.png",
                    "Supplemental_File_1_Supplementary_Figures.docx",
                }
                actual_names = {p.name for p in journal_folder.iterdir() if p.is_file()}
                self.assertEqual(actual_names, expected_names)
                self.assertNotIn("manifest.json", actual_names)
                self.assertEqual(packagefreeze.verify_journal_package_dir(proj), [])

                # Freeze at S24 also records and verifies journal_package_dir, and switching journals keeps prior journal folder intact
                packagefreeze.write_freeze(proj)
                ok_frz, frz_probs, _ = packagefreeze.verify_freeze(proj)
                self.assertTrue(ok_frz, msg=frz_probs)
                frz_doc = json.loads((proj / packagefreeze.FREEZE_REL).read_text(encoding="utf-8"))
                self.assertEqual(frz_doc["journal_package_dir"], "08_submission/Journal of Translational Clinical Medicine")

                # Switch target journal -> second journal folder coexists cleanly alongside the first!
                (proj / "08_submission/target_journal.json").write_text(
                    json.dumps({"journal": "European Heart Journal: Acute Care", "issn": "8765-4321", "blinded_main_manuscript": True}),
                    encoding="utf-8",
                )
                second_dir = packagefreeze.sync_journal_package_dir(proj)
                self.assertIsNotNone(second_dir)
                self.assertEqual(second_dir.name, "European Heart Journal - Acute Care")
                self.assertTrue(journal_folder.is_dir())
                self.assertTrue(second_dir.is_dir())
            finally:
                if old_env is None:
                    os.environ.pop("MEDPAPER_PROJECT", None)
                else:
                    os.environ["MEDPAPER_PROJECT"] = old_env

    def test_26_s24_journal_switch_full_lifecycle_archive_and_receipt_isolation(self) -> None:
        """Universal Bug 16 verification: S24 journal-switch exempts byte-archived S24 review outputs/locks, avoids false deleted_files on independent_submission_audit.md, and isolates prior-journal receipts."""
        from docx import Document
        from wfcore import determinism, journalcontext as jc, registry, revision
        from wfcore.checks import Ctx, get as get_check, load_all
        from wfcore.packagefreeze import _sha256
        from wfcore.readiness import atomic_json
        from wfcore.state import State

        load_all()
        pipe = registry.load()

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "project"
            for d in (
                "00_input",
                "07_manuscript",
                "08_submission/bundle",
                "08_submission/integration",
                ".wf/revisions",
            ):
                (proj / d).mkdir(parents=True, exist_ok=True)
            state = State(proj).create("medpaper", "1.32.0", "S24_package_human_review")

            # Seed shared author_info & frozen science
            author_file = proj / "00_input/author_info.json"
            author_file.write_text(json.dumps({"corresponding": {"email": "lead@example.org"}}, indent=2), encoding="utf-8")
            (proj / "07_manuscript/full_manuscript.md").write_text("# Title\n\n# Abstract\n\nFrozen science.\n", encoding="utf-8")

            # Seed Journal A (double-blind, completed S24 review + freeze + locks + prior closed round R001)
            with mock.patch("wfcore.scientificfreeze.verify", return_value=(True, [], {"freeze_id": "SCI_FREEZE_1"})):
                jc.begin(proj, {
                    "journal": "Synthetic Journal Alpha",
                    "issn": "1111-2222",
                    "article_type": "Original Article",
                    "submission_stage": "initial",
                    "guidelines_url": "https://alpha.example.org/guide",
                })
            tp_docx_a = proj / "08_submission/bundle/title_page.docx"
            tp_docx_a.parent.mkdir(parents=True, exist_ok=True)
            doc_tp = Document()
            doc_tp.add_paragraph("Journal Alpha separate title page")
            doc_tp.save(tp_docx_a)
            ms_docx_a = proj / "08_submission/bundle/manuscript.docx"
            doc_ms_a = Document()
            doc_ms_a.add_paragraph("Journal Alpha blinded manuscript")
            doc_ms_a.save(ms_docx_a)

            # Prior closed S24 round R001 under Journal Alpha (touched 00_input/author_info.json + 08_submission/bundle/title_page.docx)
            r001 = {
                "schema_version": 2,
                "round_id": "R001",
                "status": "complete",
                "review_stage": "S24_package_human_review",
                "baseline": {},
                "allowed_files": ["00_input/author_info.json", "08_submission/bundle/title_page.docx"],
                "validation": {
                    "ok": True,
                    "input_signature": "sig_r001",
                    "results": [{"check": "author_placement_consistent", "ok": True}],
                    "artifact_hashes": {
                        "00_input/author_info.json": _sha256(author_file),
                        "08_submission/bundle/title_page.docx": _sha256(tp_docx_a),
                    },
                    "artifact_content": {
                        "08_submission/bundle/title_page.docx": determinism.content_sha256(tp_docx_a),
                    },
                },
                "items": [{
                    "id": "R001-01",
                    "kind": "title-page-or-statements",
                    "status": "done",
                    "validated_by": ["author_placement_consistent"],
                    "changed_files": [
                        determinism.receipt(author_file, "00_input/author_info.json"),
                        determinism.receipt(tp_docx_a, "08_submission/bundle/title_page.docx"),
                    ],
                }],
            }
            atomic_json(proj / ".wf/revisions/R001.json", r001)

            # Create Journal Alpha's S24 review outputs & .wf journal locks BEFORE starting journal-switch R002
            (proj / "08_submission/package_human_review.md").write_text("# Package presented\nAlpha review.\n", encoding="utf-8")
            (proj / "08_submission/independent_submission_audit.md").write_text("# Verdict\n\nPASS\n\nFreeze ID: ALPHA_FRZ\n", encoding="utf-8")
            (proj / "08_submission/package_review_freeze.json").write_text(json.dumps({"freeze_id": "ALPHA_FRZ"}), encoding="utf-8")
            (proj / ".wf/benchmark_journal_lock.json").write_text(json.dumps({"journal": "Alpha"}), encoding="utf-8")
            (proj / ".wf/executor_acceptance_journal_pre.json").write_text(json.dumps({"stage": "S22"}), encoding="utf-8")
            (proj / ".wf/executor_acceptance_journal_final.json").write_text(json.dumps({"stage": "S23"}), encoding="utf-8")

            # Open active journal-switch round R002 at S24
            r002 = {
                "schema_version": 2,
                "round_id": "R002",
                "status": "active",
                "review_stage": "S24_package_human_review",
                "baseline": revision.snapshot(proj),
                "items": [{
                    "id": "R002-01",
                    "kind": "journal-switch",
                    "owning_stage": "S20_journal",
                    "change_type": "administrative",
                    "affected_sources": ["08_submission/target_journal.json"],
                    "status": "pending",
                }],
            }
            revision.plan_scope(proj, pipe, r002)
            # Confirm independent_submission_audit.md is protected in REVIEW_OUTPUTS (not in allowed_files)
            self.assertNotIn("08_submission/independent_submission_audit.md", r002["allowed_files"])
            self.assertNotIn("08_submission/package_human_review.md", r002["allowed_files"])
            self.assertNotIn("08_submission/package_review_freeze.json", r002["allowed_files"])

            atomic_json(proj / ".wf/revisions/R002.json", r002)
            state.load()
            state.data["active_revision_round"] = "R002"
            state.save()

            # Execute journal.py begin for Journal Beta (single-blind, no separate title_page.docx!)
            with mock.patch("wfcore.scientificfreeze.verify", return_value=(True, [], {"freeze_id": "SCI_FREEZE_1"})):
                beta_ctx = jc.begin(proj, {
                    "journal": "Synthetic Journal Beta",
                    "issn": "3333-4444",
                    "article_type": "Original Research",
                    "submission_stage": "initial",
                    "guidelines_url": "https://beta.example.org/guide",
                })
            arch_dir = proj / str(beta_ctx["previous_archive"])
            self.assertTrue((arch_dir / "package_human_review.md").is_file())
            self.assertTrue((arch_dir / "independent_submission_audit.md").is_file())
            self.assertTrue((arch_dir / "package_review_freeze.json").is_file())
            self.assertFalse((proj / "08_submission/package_human_review.md").exists())

            # 1) Core Bug 16 check: archived S24 review outputs & journal locks produce ZERO scope_problems!
            self.assertEqual(revision.scope_problems(proj, r002), [])

            # Negative guard A: tampering with or deleting the archive copy (simulating unarchived deletion) MUST fail scope_problems!
            saved_arch_rev = (arch_dir / "package_human_review.md").read_bytes()
            (arch_dir / "package_human_review.md").write_bytes(b"corrupted archive bytes")
            bad_scope = revision.scope_problems(proj, r002)
            self.assertTrue(any("08_submission/package_human_review.md" in p for p in bad_scope), msg=bad_scope)
            (arch_dir / "package_human_review.md").write_bytes(saved_arch_rev)
            self.assertEqual(revision.scope_problems(proj, r002), [])

            # 2) Build Journal Beta's non-blinded manuscript.docx (no title_page.docx!), close R002, then freeze S24 for Journal Beta
            (proj / "08_submission/bundle").mkdir(parents=True, exist_ok=True)
            ms_docx_b = proj / "08_submission/bundle/manuscript.docx"
            doc_ms_b = Document()
            doc_ms_b.add_paragraph("Journal Beta non-blinded manuscript with page-1 authors")
            doc_ms_b.save(ms_docx_b)

            files_now = revision.snapshot(proj)
            allowed_set = set(r002["allowed_files"])
            r002["validation"] = {
                "ok": True,
                "input_signature": "sig_r002",
                "results": [{"check": "journal_workspace_ready", "ok": True}],
                "artifact_hashes": {
                    rel: _sha256(proj / rel)
                    for rel in files_now
                    if revision.is_in_allowed_scope(rel, allowed_set) and not revision.renewable(rel)
                },
                "deleted_files": sorted(
                    rel for rel in r002["baseline"]
                    if rel not in files_now and revision.is_in_allowed_scope(rel, allowed_set) and not revision.renewable(rel)
                ),
                "artifact_content": {
                    "08_submission/bundle/manuscript.docx": determinism.content_sha256(ms_docx_b),
                },
            }
            self.assertNotIn("08_submission/independent_submission_audit.md", r002["validation"]["deleted_files"])
            r002["items"][0].update({
                "status": "done",
                "validated_by": ["journal_workspace_ready"],
                "changed_files": [
                    determinism.receipt(proj / "08_submission/target_journal.json", "08_submission/target_journal.json"),
                    determinism.receipt(ms_docx_b, "08_submission/bundle/manuscript.docx"),
                ],
            })
            r002["status"] = "complete"
            atomic_json(proj / ".wf/revisions/R002.json", r002)
            state.load()
            state.data.pop("active_revision_round", None)
            state.save()

            # Now create Journal Beta's fresh S24 review outputs (package_human_review.md, independent_submission_audit.md, package_review_freeze.json)
            (proj / "08_submission/package_human_review.md").write_text("# Package presented\nBeta review.\n", encoding="utf-8")
            (proj / "08_submission/independent_submission_audit.md").write_text("# Verdict\n\nPASS\n\nFreeze ID: BETA_FRZ\n", encoding="utf-8")
            (proj / "08_submission/package_review_freeze.json").write_text(json.dumps({"freeze_id": "BETA_FRZ"}), encoding="utf-8")

            s24_ctx = Ctx(pipe, state.load(), proj, pipe.stage("S24_package_human_review"), {})
            closed_ok = get_check("revision_rounds_closed")(s24_ctx)
            self.assertTrue(closed_ok.ok, msg=closed_ok.detail)

            # Negative guard B: cross-journal shared source (00_input/author_info.json from R001) MUST still be drift-protected!
            good_author_bytes = author_file.read_bytes()
            author_file.write_text(json.dumps({"corresponding": {"email": "tampered@example.org"}}), encoding="utf-8")
            closed_bad_shared = get_check("revision_rounds_closed")(s24_ctx)
            self.assertFalse(closed_bad_shared.ok)
            self.assertIn("00_input/author_info.json", closed_bad_shared.detail)
            author_file.write_bytes(good_author_bytes)

            # Negative guard C: post-closure drift on Journal Beta's own manuscript.docx (R002) MUST still fail!
            doc_tamper = Document(ms_docx_b)
            doc_tamper.add_paragraph("Unapproved post-closure edit")
            doc_tamper.save(ms_docx_b)
            closed_bad_beta = get_check("revision_rounds_closed")(s24_ctx)
            self.assertFalse(closed_bad_beta.ok)
            self.assertIn("08_submission/bundle/manuscript.docx", closed_bad_beta.detail)

    def test_27_s24_lifecycle_checks_decoupled_during_rework_and_enforced_at_stage_gate(self):
        """Universal Bug 17 verification: discussion_review_verified and final_copy_verified are excluded from scoped rework checks (including legacy persisted R*.json) so S24 journal-switch and presentation rounds can close before starting P002, while S24 stage gates strictly enforce both."""
        from wfcore import journalcontext as jc
        from wfcore import registry, reviewrounds as rr, revision
        from wfcore.checks import Ctx, get as get_check, load_all
        from wfcore.packagefreeze import _sha256
        from wfcore.readiness import atomic_json
        from wfcore.state import State

        load_all()
        pipe = registry.load()

        with tempfile.TemporaryDirectory(prefix="medpaper_bug17_") as td:
            proj = Path(td)
            state = State(proj, ".wf").create("medpaper", "1.32.0", "S24_package_human_review")
            state.data["current"] = "S24_package_human_review"
            state.save()

            (proj / "00_input").mkdir(parents=True, exist_ok=True)
            author_file = proj / "00_input/author_info.json"
            author_file.write_text(json.dumps({"corresponding": {"email": "lead@example.org"}}), encoding="utf-8")

            with mock.patch("wfcore.scientificfreeze.verify", return_value=(True, [], {"freeze_id": "SCI_FRZ_27"})):
                jc.begin(proj, {
                    "journal": "Synthetic Journal Alpha",
                    "issn": "1111-2222",
                    "article_type": "Original Article",
                    "submission_stage": "initial",
                    "guidelines_url": "https://alpha.example.org/guide",
                })

            # Seed Journal Alpha's completed P001 review round and frozen audit report
            (proj / "08_submission/bundle").mkdir(parents=True, exist_ok=True)
            ms_alpha = proj / "08_submission/bundle/manuscript.txt"
            ms_alpha.write_text("Synthetic clinical cohort upload for Alpha.", encoding="utf-8")
            atomic_json(proj / "08_submission/bundle/manifest.json", {
                "items": [{"role": "manuscript", "file": "08_submission/bundle/manuscript.txt"}],
            })
            p001 = rr.start(proj, "package")
            self.assertEqual(p001["id"], "P001")
            p001_headings = [
                "Reader comprehension",
                "Medical presentation",
                "Discussion audit",
                "Editorial screening and low-level errors",
                "Guideline compliance",
            ]
            p001_body = "\n\n".join(
                f"## {h}\n"
                "Discussion avoids restating Results numbers, compares findings with prior cohort studies and explains "
                "heterogeneity reasons, evaluates biological mechanisms, and states clinical implications for practice."
                for h in p001_headings
            )
            p001_meta = {
                "reviewed_artifacts": p001["reviewed_artifacts"],
                "findings": [],
                "finding_inventory_complete": True,
                "section_verdicts": {h: "no_actionable_findings" for h in p001_headings},
            }
            p001_rep = proj / "temp/p001_report.md"
            p001_rep.parent.mkdir(parents=True, exist_ok=True)
            p001_rep.write_text(p001_body + "\n```json\n" + json.dumps(p001_meta) + "\n```\n", encoding="utf-8")
            rr.attach(proj, "package", p001_rep)
            rr.close(proj, "package", [], [], 0)
            rr.decide(proj, "package", "no_further_review", "我确认这一版")
            (proj / "08_submission/independent_submission_audit.md").write_text(
                "# Verdict\n\nPASS\n\nFreeze ID: ALPHA_27\n", encoding="utf-8"
            )

            # 1) Open S24 journal-switch round R008
            r008 = {
                "schema_version": 2,
                "round_id": "R008",
                "status": "active",
                "review_stage": "S24_package_human_review",
                "baseline": revision.snapshot(proj),
                "items": [{
                    "id": "R008-01",
                    "kind": "journal-switch",
                    "owning_stage": "S20_journal",
                    "change_type": "administrative",
                    "affected_sources": ["08_submission/target_journal.json"],
                    "status": "pending",
                }],
            }
            revision.plan_scope(proj, pipe, r008)
            planned_check_names = {row["spec"]["check"] for row in r008["checks"]}
            # Post-close review/freeze lifecycle gates MUST NOT be in scoped revision checks
            self.assertNotIn("discussion_review_verified", planned_check_names)
            self.assertNotIn("final_copy_verified", planned_check_names)
            self.assertNotIn("review_round_approved", planned_check_names)
            # Meanwhile prose Discussion quality gate MUST remain enforced!
            self.assertIn("discussion_discipline", planned_check_names)

            atomic_json(proj / ".wf/revisions/R008.json", r008)
            state = State(proj, ".wf").load()
            state.data["active_revision_round"] = "R008"
            state.save()

            # Switch to Journal Beta: archives package.json and independent_submission_audit.md!
            with mock.patch("wfcore.scientificfreeze.verify", return_value=(True, [], {"freeze_id": "SCI_FRZ_27"})):
                jc.begin(proj, {
                    "journal": "Synthetic Journal Beta",
                    "issn": "5555-6666",
                    "article_type": "Original Article",
                    "submission_stage": "initial",
                    "guidelines_url": "https://beta.example.org/guide",
                })
            self.assertIsNone(rr.latest(proj, "package"))
            self.assertFalse((proj / "08_submission/independent_submission_audit.md").exists())

            # 2) Forward compatibility: even if a pre-upgrade persisted R008.json still listed
            # discussion_review_verified / final_copy_verified in r008["checks"], _selected_checks filters them out!
            legacy_r008 = {
                **r008,
                "checks": [
                    *r008["checks"],
                    {"stage": "S24_package_human_review", "spec": {"check": "discussion_review_verified", "since": "1.28.0"}},
                    {"stage": "S24_package_human_review", "spec": {"check": "final_copy_verified"}},
                ],
            }
            selected_names = {row["spec"]["check"] for row in revision._selected_checks(State(proj, ".wf").load(), legacy_r008)}
            self.assertNotIn("discussion_review_verified", selected_names)
            self.assertNotIn("final_copy_verified", selected_names)
            self.assertIn("discussion_discipline", selected_names)

            # 3) Close R008, start P002 for Journal Beta, and prove S24 stage gate STILL strictly enforces Discussion audit!
            state = State(proj, ".wf").load()
            state.data.pop("active_revision_round", None)
            state.save()
            (proj / "08_submission/bundle").mkdir(parents=True, exist_ok=True)
            ms_beta = proj / "08_submission/bundle/manuscript.txt"
            ms_beta.write_text("Synthetic clinical cohort upload for Beta.", encoding="utf-8")
            atomic_json(proj / "08_submission/bundle/manifest.json", {
                "items": [{"role": "manuscript", "file": "08_submission/bundle/manuscript.txt"}],
            })

            # Before P002 attaches a report, S24 stage gate discussion_review_verified MUST fail
            s24_ctx = Ctx(pipe, State(proj, ".wf").load(), proj, pipe.stage("S24_package_human_review"), {"since": "1.28.0"})
            pre_p002_res = get_check("discussion_review_verified")(s24_ctx)
            self.assertFalse(pre_p002_res.ok)

            p002 = rr.start(proj, "package")
            self.assertEqual(p002["id"], "P002")
            self.assertEqual(p002["mode"], "full")

            # Attach a P002 report that OMITS ## Discussion audit -> S24 stage gate MUST reject it!
            incomplete_headings = [
                "Reader comprehension",
                "Medical presentation",
                "Editorial screening and low-level errors",
                "Guideline compliance",
            ]
            bad_body = "\n\n".join(
                f"## {h}\n"
                "Synthetic independent reviewer observation covering cohort population, endpoint scale, denominators, and guideline rules."
                for h in incomplete_headings
            )
            bad_meta = {
                "reviewed_artifacts": p002["reviewed_artifacts"],
                "findings": [],
                "finding_inventory_complete": True,
                "section_verdicts": {h: "no_actionable_findings" for h in incomplete_headings},
            }
            bad_rep = proj / "temp/p002_bad.md"
            bad_rep.write_text(bad_body + "\n```json\n" + json.dumps(bad_meta) + "\n```\n", encoding="utf-8")
            rr.attach(proj, "package", bad_rep)
            missing_disc_audit = get_check("discussion_review_verified")(s24_ctx)
            self.assertFalse(missing_disc_audit.ok)
            self.assertIn("Discussion audit", missing_disc_audit.detail)

            # Restart as P003 with complete ## Discussion audit -> S24 stage gate MUST pass!
            p003 = rr.restart(proj, "package", "Re-run independent audit with required Discussion audit section.")
            self.assertEqual(p003["id"], "P003")
            good_body = "\n\n".join(
                f"## {h}\n"
                "Discussion avoids restating Results tables, compares findings with prior published studies and explains "
                "reasons for differences, examines biological mechanisms, and outlines clinical implications."
                for h in p001_headings
            )
            good_meta = {
                "reviewed_artifacts": p003["reviewed_artifacts"],
                "findings": [],
                "finding_inventory_complete": True,
                "section_verdicts": {h: "no_actionable_findings" for h in p001_headings},
            }
            good_rep = proj / "temp/p003_good.md"
            good_rep.write_text(good_body + "\n```json\n" + json.dumps(good_meta) + "\n```\n", encoding="utf-8")
            rr.attach(proj, "package", good_rep)
            ok_disc_audit = get_check("discussion_review_verified")(s24_ctx)
            self.assertTrue(ok_disc_audit.ok, msg=ok_disc_audit.detail)

            # 4) Verify final_copy_verified still enforces binding drift at S24 stage gate when PASS_AUTHOR_FINAL_COPY is set
            state = State(proj, ".wf").load()
            state.record_decision("submission_package_independent_audit", "PASS_AUTHOR_FINAL_COPY", "Bound to author final copy")
            (proj / "08_submission/final_copy").mkdir(parents=True, exist_ok=True)
            fc_file = proj / "08_submission/final_copy/manuscript.txt"
            fc_file.write_text("Author copy.", encoding="utf-8")
            atomic_json(proj / ".wf/final_copy.json", {
                "source_freeze_id": "BETA_FRZ",
                "check": {
                    "ok": True,
                    "files": {"08_submission/final_copy/manuscript.txt": _sha256(fc_file)},
                    "bindings": {"00_input/author_info.json": "stale_hash_before_amendment"},
                },
            })
            fc_gate_res = get_check("final_copy_verified")(
                Ctx(pipe, State(proj, ".wf").load(), proj, pipe.stage("S24_package_human_review"), {})
            )
            self.assertFalse(fc_gate_res.ok)
            self.assertIn("00_input/author_info.json", fc_gate_res.detail)

    def test_28_build_docx_tables_precede_figure_legends_restore_portrait_and_bind_baseline(self):
        """Universal Bug 18 verification: build_docx.py natively emits References -> Tables (Portrait/Landscape) -> Figure legends (Portrait, new page), passes package_content baseline capture, and blocks table-after-legends or unseparated-legends regressions."""
        from docx import Document
        from docx.enum.section import WD_ORIENT
        from docx.oxml.ns import qn
        from manuscript import build_docx
        from tables.threeline import write_workbook
        from wfcore import figurelegends, packagecontent, submission, submissionlayout
        from wfcore.readiness import atomic_json
        from wfcore.state import State

        with tempfile.TemporaryDirectory(prefix="medpaper_bug18_") as td:
            proj = Path(td)
            for d in ("01_protocol", "04_tables/main", "05_figures/out", "06_refs", "08_submission/integration", "08_submission/bundle"):
                (proj / d).mkdir(parents=True, exist_ok=True)

            # Build Table 1 (portrait, 3 cols) and Table 2 (wide landscape, 9 cols)
            t1_xlsx = proj / "04_tables/main/Table_1.xlsx"
            write_workbook(t1_xlsx, [
                {
                    "sheet": "Table 1",
                    "title": "Table 1. Baseline clinical characteristics of the cohort",
                    "header": ["Variable", "Control (n = 200)", "Intervention (n = 200)"],
                    "rows": [
                        ["Age, mean (SD), years", "61.4 (8.2)", "61.8 (7.9)"],
                        ["Female sex, n (%)", "96 (48.0)", "102 (51.0)"],
                    ],
                    "footnotes": ["Abbreviations: SD, standard deviation."],
                }
            ])

            t2_xlsx = proj / "04_tables/main/Table_2.xlsx"
            write_workbook(t2_xlsx, [
                {
                    "sheet": "Table 2",
                    "title": "Table 2. Multivariable time-to-event outcomes across prespecified clinical strata",
                    "header": ["Endpoint", "Events/N", "Model 1 HR", "Model 1 P", "Model 2 HR", "Model 2 P", "Model 3 HR", "Model 3 P", "Interaction P"],
                    "rows": [
                        ["Primary composite", "84/400", "0.74 (0.58-0.94)", "0.014", "0.76 (0.59-0.97)", "0.028", "0.77 (0.60-0.99)", "0.041", "0.42"],
                    ],
                    "footnotes": ["Abbreviations: HR, hazard ratio."],
                }
            ])

            state = State(proj, ".wf").create("medpaper", "1.32.0", "S23_package")
            state.data["current"] = "S23_package"
            state.data["journal_context_required"] = False
            state.save()

            tables_spec = proj / "08_submission/integration/main_tables.json"
            atomic_json(tables_spec, {
                "tables": [
                    {"id": "Table 1", "file": "04_tables/main/Table_1.xlsx", "sheet": "Table 1", "orientation": "portrait"},
                    {"id": "Table 2", "file": "04_tables/main/Table_2.xlsx", "sheet": "Table 2", "orientation": "landscape"},
                ]
            })

            atomic_json(proj / "01_protocol/artifact_plan.json", {
                "main_tables": [
                    {"id": "Table 1", "file": "04_tables/main/Table_1.xlsx"},
                    {"id": "Table 2", "file": "04_tables/main/Table_2.xlsx"},
                ],
                "supp_tables": [],
                "main_figures": [
                    {"id": "Figure 1", "file": "05_figures/out/Figure_1.png"},
                ],
                "supp_figures": [],
            })

            atomic_json(proj / "08_submission/target_journal.json", {
                "journal": "Journal of Clinical Synthesis",
                "issn": "1234-5679",
                "article_type": "Original Article",
                "blinded_main_manuscript": True,
            })
            atomic_json(proj / "08_submission/submission_requirements.json", {
                "article_type": "Original Article",
                "blinding": {"mode": "double_blind", "source": "Official author instructions"},
                "word_count": {"source": "Official guide", "include_sections": ["Introduction", "Methods", "Results", "Discussion"], "limit": 4000},
            })
            style_path = proj / "08_submission/docx_style.json"
            atomic_json(style_path, {
                "paper_size": "A4",
                "margins_in": 1.0,
                "font_family": "Times New Roman",
                "body_font_pt": 12,
                "title_font_pt": 14,
                "section_heading_font_pt": 12,
                "subsection_heading_font_pt": 12,
                "line_spacing": 2.0,
                "paragraph_spacing_after_pt": 0,
                "all_text_black": True,
                "external_hyperlinks": False,
                "page_numbers": True,
                "reference_separator": "space",
                "figure_legend_scope": "main",
            })

            bib_path = proj / "06_refs/refs.bib"
            bib_path.write_text(
                "@article{trial2024,\n"
                "  author = {Adams, Laura and Chen, Wei},\n"
                "  title = {Prospective Evaluation of Biomarker Guided Therapy},\n"
                "  journal = {Journal of Clinical Medicine},\n"
                "  year = {2024},\n"
                "  volume = {18},\n"
                "  pages = {101--112}\n"
                "}\n",
                encoding="utf-8",
            )

            ms_md = proj / "08_submission/integration/full_manuscript.md"
            ms_md.write_text(
                "# Prospective Clinical Cohort Analysis of Guided Therapy Outcomes\n\n"
                "# Abstract\n\nBackground and summary of clinical cohort findings across treatment arms.\n\n"
                "Keywords: cohort study, clinical outcomes, guided therapy\n\n"
                "# Introduction\n\nPrior clinical evidence established baseline risk [@trial2024].\n\n"
                "# Methods\n\nEligible adults were followed prospectively.\n\n"
                "# Results\n\nBaseline characteristics (Table 1), multivariable hazards (Table 2), and cumulative incidence (Figure 1) were evaluated.\n\n"
                "# Discussion\n\nPrincipal findings align with biological expectations.\n\n"
                "# References\n\n::: {#refs}\n:::\n\n"
                "# Figure legends\n\n"
                "## Figure 1\n\nCumulative incidence curves across treatment groups over 36 months with shaded 95% confidence intervals.\n",
                encoding="utf-8",
            )

            ms_docx = proj / "08_submission/bundle/manuscript.docx"
            with mock.patch.dict(os.environ, {"MEDPAPER_PROJECT": str(proj)}):
                rc = build_docx.main([
                    "build",
                    "--kind", "manuscript",
                    "--input", str(ms_md),
                    "--bibliography", str(bib_path),
                    "--csl", "vancouver",
                    "--tables-json", str(tables_spec),
                    "--style-config", str(style_path),
                    "--output", str(ms_docx),
                ])
            self.assertEqual(rc, 0)

            # 1) Verify body element sequence is strictly: References -> Table 1 -> Table 2 -> Figure legends
            built_doc = Document(ms_docx)
            children = list(built_doc.element.body)
            idx_ref = next(
                i for i, el in enumerate(children)
                if el.tag == qn("w:p") and "".join(t.text or "" for t in el.iter(qn("w:t"))).strip() == "References"
            )
            tbl_positions = [i for i, el in enumerate(children) if el.tag == qn("w:tbl")]
            self.assertEqual(len(tbl_positions), 2)
            idx_leg = next(
                i for i, el in enumerate(children)
                if el.tag == qn("w:p") and "".join(t.text or "" for t in el.iter(qn("w:t"))).strip() == "Figure legends"
            )
            self.assertLess(idx_ref, tbl_positions[0])
            self.assertLess(tbl_positions[0], tbl_positions[1])
            self.assertLess(tbl_positions[1], idx_leg)

            # 2) Verify section orientations: Body(Portrait) -> Table1(Portrait) -> Table2(Landscape) -> Figure legends(Portrait!)
            self.assertEqual(len(built_doc.sections), 4)
            self.assertEqual(built_doc.sections[0].orientation, WD_ORIENT.PORTRAIT)
            self.assertEqual(built_doc.sections[1].orientation, WD_ORIENT.PORTRAIT)
            self.assertEqual(built_doc.sections[2].orientation, WD_ORIENT.LANDSCAPE)
            self.assertGreater(built_doc.sections[2].page_width, built_doc.sections[2].page_height)
            self.assertEqual(built_doc.sections[3].orientation, WD_ORIENT.PORTRAIT)
            self.assertLess(built_doc.sections[3].page_width, built_doc.sections[3].page_height)

            # Confirm no redundant <w:br w:type="page"/> was injected at start of Figure legends on top of the section break
            leg_p = children[idx_leg]
            self.assertEqual(
                [br for br in leg_p.iter(qn("w:br")) if br.get(qn("w:type")) == "page"],
                [],
            )

            # 3) Verify package_content baseline capture & verify succeed cleanly on the native build output!
            atomic_json(proj / "08_submission/bundle/manifest.json", {
                "items": [{"role": "manuscript", "file": "08_submission/bundle/manuscript.docx", "upload": True}],
            })
            packagecontent.write_baseline(proj, replace=True)
            ok_base, base_details, _ = packagecontent.verify_baseline(proj)
            self.assertTrue(ok_base, msg=base_details)

            # Verify docx_sections cleanly isolates References and Figure legends from table captions/notes
            _, sec_map, _ = submission.docx_sections(ms_docx)
            self.assertNotIn("Multivariable time-to-event", sec_map.get("References", ""))
            self.assertIn("Cumulative incidence curves", sec_map.get("Figure legends", ""))

            # 4) Negative guard A: if the section break between Table 2 and Figure legends is removed
            # (even though Table 1 still has a section break!), docx_figure_legends_starts_on_new_page MUST fail!
            import xml.etree.ElementTree as ET
            import zipfile

            unsep_docx = proj / "08_submission/bundle/unseparated_legends.docx"
            bad_doc = Document(ms_docx)
            # Remove the section break attached to Table 2's trailing footnote paragraph (immediately preceding Figure legends)
            for k in range(tbl_positions[1], idx_leg):
                el = list(bad_doc.element.body)[k]
                if el.tag == qn("w:p"):
                    ppr = el.find(qn("w:pPr"))
                    if ppr is not None:
                        sect = ppr.find(qn("w:sectPr"))
                        if sect is not None:
                            ppr.remove(sect)
            bad_doc.save(unsep_docx)
            with zipfile.ZipFile(unsep_docx) as zf:
                bad_root = ET.fromstring(zf.read("word/document.xml"))
            self.assertFalse(figurelegends.docx_figure_legends_starts_on_new_page(bad_root, proj))

            # 5) Negative guard B: placing a table AFTER Figure legends MUST fail docx_table_placement_problems!
            rev_docx = proj / "08_submission/bundle/reversed_order.docx"
            rev_doc = Document()
            rev_doc.add_paragraph("Title")
            rev_doc.add_paragraph("References")
            rev_doc.add_paragraph("1. Adams L, Chen W. J Clin Med. 2024;18:101-112.")
            rev_doc.add_paragraph("Figure legends")
            rev_doc.add_paragraph("Figure 1. Curve.")
            rev_doc.add_section()
            rev_doc.add_paragraph("Table 1. Misplaced after Figure legends")
            rev_doc.add_table(rows=2, cols=2)
            rev_doc.save(rev_docx)
            rev_probs = submissionlayout.docx_table_placement_problems(rev_docx, proj, tables_mode="after_references")
            self.assertTrue(any("appear after Figure legends" in p for p in rev_probs), msg=rev_probs)

    def test_29_sectioned_title_page_declarations_url_sanitization_and_docx_parity(self):
        """Universal Bug 19 verification: single-source title page supports structured # Acknowledgements + # Declarations (8 subsections), strips http(s):// URL schemes to prevent Word hyperlinks, and passes real Pandoc build_docx + verify_author_placement."""
        from docx import Document
        from manuscript import build_docx
        from wfcore import authorblock, journalspec
        from wfcore.readiness import atomic_json
        from wfcore.state import State

        with tempfile.TemporaryDirectory(prefix="medpaper_bug19_") as td:
            proj = Path(td)
            for d in ("00_input", "01_protocol", "07_manuscript", "08_submission/integration", "08_submission/bundle"):
                (proj / d).mkdir(parents=True, exist_ok=True)
            state = State(proj, ".wf").create("medpaper", "1.32.0", "S23_package")
            state.data["current"] = "S23_package"
            state.data["journal_context_required"] = False
            state.save()

            (proj / "07_manuscript/title.md").write_text(
                "# Prospective Biomarker Trajectories and Functional Aging Outcomes in Older Adults\n",
                encoding="utf-8",
            )
            atomic_json(proj / "01_protocol/artifact_plan.json", {
                "main_figures": [], "supp_figures": [], "main_tables": [], "supp_tables": [],
            })
            atomic_json(proj / "08_submission/target_journal.json", {
                "journal": "International Journal of Population Medicine",
                "issn": "2222-3333",
                "article_type": "Original Article",
                "blinded_main_manuscript": True,
                "guidelines_url": "https://journal.example.org/instructions",
            })
            atomic_json(proj / "08_submission/submission_requirements.json", {
                "article_type": "Original Article",
                "required_upload_roles": ["manuscript", "title_page", "cover_letter"],
                "blinding": {"mode": "double_blind", "source": "Official instructions"},
                "word_count": {"source": "Official instructions", "include_sections": ["Introduction", "Methods", "Results", "Discussion"], "limit": 4500},
            })
            style_path = proj / "08_submission/docx_style.json"
            atomic_json(style_path, {
                "paper_size": "A4",
                "margins_in": 1.0,
                "font_family": "Times New Roman",
                "body_font_pt": 12,
                "title_font_pt": 14,
                "section_heading_font_pt": 12,
                "subsection_heading_font_pt": 12,
                "line_spacing": 2.0,
                "paragraph_spacing_after_pt": 0,
                "all_text_black": True,
                "external_hyperlinks": False,
                "page_numbers": True,
                "reference_separator": "space",
            })

            author_payload = {
                "authors": [
                    {
                        "name": "Clara Lindqvist",
                        "degrees": "MD, PhD",
                        "affiliations": [1],
                        "orcid": "0000-0002-1825-0097",
                    },
                    {
                        "name": "Henrik Solberg",
                        "degrees": "PhD",
                        "affiliations": [1],
                        "orcid": None,
                        "orcid_absent_reason": "Co-author has not registered an ORCID identifier.",
                    },
                ],
                "affiliations": [
                    "Department of Geriatric Epidemiology, Nordic Clinical Institute, Stockholm 17177, Sweden",
                ],
                "corresponding": {
                    "name": "Clara Lindqvist",
                    "address": "Department of Geriatric Epidemiology, Nobels Vag 12, Stockholm 17177, Sweden",
                    "phone": "+46-8-524-80000",
                    "email": "clara.lindqvist@example.org",
                },
                "acknowledgements": "We thank the longitudinal cohort field investigators and participants across 28 survey centers.",
                "funding": "This study received no external grant funding.",
                "competing_interests": "The authors declare that they have no competing interests.",
                "ethics_approval": "Approved by the Institutional Review Board (Approval No. IRB00001052-11015).",
                "consent_to_participate": "Written informed consent was obtained from all participants prior to enrollment.",
                "consent_for_publication": "Not applicable because all analyzed records are fully de-identified.",
                "availability_of_data_and_material": "De-identified cohort datasets are publicly accessible at https://public-cohort.example.org/datasets/v4 upon registration.",
                "code_availability": "Reproducible R and Python analysis scripts are archived at [analysis repository](https://code.example.org/clinical/aging-pipeline).",
                "authors_contributions": {
                    "Clara Lindqvist": ["Conceptualization", "Methodology", "Writing - original draft"],
                    "Henrik Solberg": ["Formal analysis", "Validation", "Writing - review & editing"],
                },
            }
            atomic_json(proj / "00_input/author_info.json", author_payload)

            tp_md = authorblock.sync_title_page_markdown(proj)
            self.assertIsNotNone(tp_md)
            rendered = tp_md.read_text(encoding="utf-8")

            # 1) Verify # Acknowledgements and # Declarations with all 8 subsections are present
            self.assertIn("# Acknowledgements\n\nWe thank the longitudinal cohort", rendered)
            self.assertIn("# Declarations", rendered)
            for sub in (
                "## Funding",
                "## Competing interests",
                "## Ethics approval",
                "## Consent to participate",
                "## Consent for publication",
                "## Availability of data and material",
                "## Code availability",
                "## Authors' contributions",
            ):
                self.assertIn(sub, rendered)

            # 2) Verify URL schemes were stripped cleanly while preserving domain/path text
            self.assertNotIn("https://", rendered)
            self.assertNotIn("http://", rendered)
            self.assertIn("public-cohort.example.org/datasets/v4", rendered)
            self.assertIn("code.example.org/clinical/aging-pipeline", rendered)

            # 3) Compile title_page.docx with real Pandoc build_docx (external_hyperlinks=False) and verify!
            tp_docx = proj / "08_submission/bundle/title_page.docx"
            with mock.patch.dict(os.environ, {"MEDPAPER_PROJECT": str(proj)}):
                rc_tp = build_docx.main([
                    "build",
                    "--kind", "title_page",
                    "--input", str(tp_md),
                    "--style-config", str(style_path),
                    "--output", str(tp_docx),
                ])
            self.assertEqual(rc_tp, 0)

            # Build anonymous double-blind manuscript.docx
            ms_docx = proj / "08_submission/bundle/manuscript.docx"
            doc_ms = Document()
            doc_ms.add_heading("Prospective Biomarker Trajectories and Functional Aging Outcomes in Older Adults", level=1)
            doc_ms.add_heading("Abstract", level=1)
            doc_ms.add_paragraph("Anonymous double-blind abstract.")
            doc_ms.core_properties.author = ""
            doc_ms.core_properties.last_modified_by = ""
            doc_ms.save(ms_docx)

            atomic_json(proj / "08_submission/bundle/manifest.json", {
                "items": [
                    {"role": "manuscript", "file": "08_submission/bundle/manuscript.docx", "upload": True},
                    {"role": "title_page", "file": "08_submission/bundle/title_page.docx", "upload": True},
                ]
            })
            self.assertEqual(authorblock.verify_author_placement(proj, "S23_package"), [])

            # Verify admin_scrub scrubs numeric administrative lines inside sectioned title_page.md
            scrubbed = journalspec.admin_scrub(rendered, proj, "08_submission/integration/title_page.md")
            self.assertNotIn("17177", scrubbed)
            self.assertNotIn("80000", scrubbed)
            self.assertNotIn("11015", scrubbed)

            # Negative guard: dropping a subsection from title_page.docx MUST fail verify_author_placement!
            tampered_doc = Document(tp_docx)
            for p in list(tampered_doc.paragraphs):
                if "Code availability" in p.text:
                    p._element.getparent().remove(p._element)
            tampered_doc.save(tp_docx)
            bad_tp = authorblock.verify_author_placement(proj, "S23_package")
            self.assertTrue(any("diverges from single-source" in x for x in bad_tp), msg=bad_tp)

    def test_30_same_round_created_files_archived_by_journal_switch_mark_and_scope(self):
        """Universal Bug 20 verification: files newly created in an active round and then archived by a same-round journal-switch pass scope_problems, rework.py mark (--deleted-file & --auto-changed), and revision_rounds_closed, while unarchived fake deletions are rejected."""
        import subprocess
        from wfcore import determinism, journalcontext as jc, registry, revision
        from wfcore.checks import Ctx, get as get_check, load_all
        from wfcore.packagefreeze import _sha256
        from wfcore.readiness import atomic_json
        from wfcore.state import State

        load_all()
        pipe = registry.load()

        with tempfile.TemporaryDirectory(prefix="medpaper_bug20_") as td:
            proj = Path(td)
            state = State(proj, ".wf").create("medpaper", "1.32.0", "S24_package_human_review")
            state.data["current"] = "S24_package_human_review"
            state.save()

            with mock.patch("wfcore.scientificfreeze.verify", return_value=(True, [], {"freeze_id": "SCI_FRZ_30"})):
                jc.begin(proj, {
                    "journal": "Synthetic Geriatrics Journal Alpha",
                    "issn": "1111-3333",
                    "article_type": "Original Article",
                    "submission_stage": "initial",
                    "guidelines_url": "https://alpha-geriatrics.example.org/guide",
                })

            # Seed an OLD pre-round historical archive to prove pre-round archives remain strictly immutable!
            old_hist_file = proj / "08_submission/journal_archives/Prior_Attempt_20260101_000000/cover_letter.md"
            old_hist_file.parent.mkdir(parents=True, exist_ok=True)
            old_hist_file.write_text("Immutable historical archive.", encoding="utf-8")

            # Capture pre-R011 baseline BEFORE creating the new Graphical Abstract files!
            initial_baseline = revision.snapshot(proj)
            ga_png_rel = "08_submission/bundle/Graphical_Abstract.png"
            ga_doc_rel = "08_submission/bundle/Graphical_Abstract_Legend.txt"
            self.assertNotIn(ga_png_rel, initial_baseline)
            self.assertNotIn(ga_doc_rel, initial_baseline)

            # Item R011-01 creates two new Journal Alpha files not in initial_baseline
            (proj / "08_submission/bundle").mkdir(parents=True, exist_ok=True)
            (proj / ga_png_rel).write_bytes(b"PNG_GRAPHICAL_ABSTRACT_PAYLOAD")
            (proj / ga_doc_rel).write_text("Graphical abstract summary caption.", encoding="utf-8")
            ga_png_sha = _sha256(proj / ga_png_rel)

            # Same round R011 is extended with R011-02 (journal-switch)
            r011 = {
                "schema_version": 2,
                "round_id": "R011",
                "status": "active",
                "review_stage": "S24_package_human_review",
                "earliest_stage": "S20_journal",
                "baseline": initial_baseline,
                "items": [
                    {
                        "id": "R011-01",
                        "kind": "journal-figure-layout",
                        "owning_stage": "S23_package",
                        "change_type": "layout",
                        "request": "Create graphical abstract files for Journal Alpha.",
                        "affected_sources": [ga_png_rel, ga_doc_rel],
                        "acceptance_criteria": ["Graphical abstract files formatted"],
                        "status": "pending",
                        "changed_files": [],
                        "validated_by": [],
                    },
                    {
                        "id": "R011-02",
                        "kind": "journal-switch",
                        "owning_stage": "S20_journal",
                        "change_type": "administrative",
                        "request": "Switch target submission to Journal Beta (no graphical abstract).",
                        "affected_sources": ["08_submission/target_journal.json"],
                        "acceptance_criteria": ["New journal context initialized"],
                        "status": "pending",
                        "changed_files": [],
                        "validated_by": [],
                    },
                ],
            }
            revision.plan_scope(proj, pipe, r011)
            atomic_json(proj / ".wf/revisions/R011.json", r011)
            state = State(proj, ".wf").load()
            state.data["active_revision_round"] = "R011"
            state.save()

            # Execute journal.py begin for Journal Beta -> moves ga_png_rel & ga_doc_rel into journal_archives/<Alpha_attempt>/
            with mock.patch("wfcore.scientificfreeze.verify", return_value=(True, [], {"freeze_id": "SCI_FRZ_30"})):
                beta_ctx = jc.begin(proj, {
                    "journal": "Synthetic Public Health Journal Beta",
                    "issn": "4444-6666",
                    "article_type": "Original Article",
                    "submission_stage": "initial",
                    "guidelines_url": "https://beta-ph.example.org/guide",
                })
            self.assertFalse((proj / ga_png_rel).exists())
            self.assertFalse((proj / ga_doc_rel).exists())
            arch_dir = proj / str(beta_ctx["previous_archive"])
            self.assertTrue((arch_dir / "bundle/Graphical_Abstract.png").is_file())

            # 1) scope_problems MUST pass cleanly for same-round created + archived files!
            self.assertEqual(revision.scope_problems(proj, r011), [])

            # Negative guard A: tampering with pre-round historical archive MUST still fail scope_problems!
            orig_hist = old_hist_file.read_text(encoding="utf-8")
            old_hist_file.write_text("Tampered pre-round archive!", encoding="utf-8")
            hist_probs = revision.scope_problems(proj, r011)
            self.assertTrue(any("Prior_Attempt_20260101_000000" in p for p in hist_probs), msg=hist_probs)
            old_hist_file.write_text(orig_hist, encoding="utf-8")
            self.assertEqual(revision.scope_problems(proj, r011), [])

            env = {**os.environ, "MEDPAPER_PROJECT": str(proj), "MEDPAPER_ROOT": str(ROOT), "PYTHONIOENCODING": "utf-8"}

            # 2) Negative guard B: --deleted-file on a fabricated path that was neither in baseline nor archived MUST fail!
            bad_mark = subprocess.run(
                [
                    sys.executable, str(ROOT / "tools/rework.py"), "mark",
                    "--project", str(proj),
                    "--item", "R011-01",
                    "--deleted-file", "08_submission/bundle/Fabricated_Never_Archived.png",
                    "--deleted-file", ga_png_rel,
                    "--deleted-file", ga_doc_rel,
                    "--validated-by", "archive verification",
                    "--summary", "Attempted bogus deletion receipt for non-existent unarchived file.",
                ],
                capture_output=True, text=True, env=env,
            )
            self.assertNotEqual(bad_mark.returncode, 0)

            # 3) Explicit --deleted-file for same-round newly created files archived by journal-switch MUST succeed!
            ok_mark_explicit = subprocess.run(
                [
                    sys.executable, str(ROOT / "tools/rework.py"), "mark",
                    "--project", str(proj),
                    "--item", "R011-01",
                    "--deleted-file", ga_png_rel,
                    "--deleted-file", ga_doc_rel,
                    "--validated-by", "journal.py begin archived prior attempt",
                    "--summary", "Prior-journal graphical abstract files archived byte-identically during journal switch.",
                ],
                capture_output=True, text=True, env=env,
            )
            self.assertEqual(ok_mark_explicit.returncode, 0, msg=ok_mark_explicit.stdout + ok_mark_explicit.stderr)
            saved_r011 = json.loads((proj / ".wf/revisions/R011.json").read_text(encoding="utf-8"))
            c_rec = next(r for r in saved_r011["items"][0]["changed_files"] if r["path"] == ga_png_rel)
            self.assertTrue(c_rec["deleted"])
            self.assertEqual(c_rec["archived_sha256"], ga_png_sha)

            # 4) --auto-changed MUST ALSO automatically detect and mark same-round archived affected_sources!
            saved_r011["items"][0]["status"] = "pending"
            saved_r011["items"][0]["changed_files"] = []
            atomic_json(proj / ".wf/revisions/R011.json", saved_r011)
            ok_mark_auto = subprocess.run(
                [
                    sys.executable, str(ROOT / "tools/rework.py"), "mark",
                    "--project", str(proj),
                    "--item", "R011-01",
                    "--auto-changed",
                    "--validated-by", "journal.py begin archived prior attempt",
                    "--summary", "Auto-detected same-round graphical abstract files archived by journal switch.",
                ],
                capture_output=True, text=True, env=env,
            )
            self.assertEqual(ok_mark_auto.returncode, 0, msg=ok_mark_auto.stdout + ok_mark_auto.stderr)

            # Complete R011-02 and verify revision_rounds_closed passes cleanly!
            saved_r011 = json.loads((proj / ".wf/revisions/R011.json").read_text(encoding="utf-8"))
            saved_r011["items"][1].update({
                "status": "done",
                "validated_by": ["journal_profile_valid"],
                "changed_files": [determinism.receipt(proj / "08_submission/target_journal.json", "08_submission/target_journal.json")],
            })
            files_now = revision.snapshot(proj)
            allowed_set = set(saved_r011["allowed_files"])
            saved_r011["validation"] = {
                "ok": True,
                "input_signature": "sig_r011",
                "results": [{"check": "journal_profile_valid", "ok": True}],
                "artifact_hashes": {
                    rel: _sha256(proj / rel)
                    for rel in files_now
                    if revision.is_in_allowed_scope(rel, allowed_set) and not revision.renewable(rel)
                },
                "deleted_files": [],
                "artifact_content": {},
            }
            saved_r011["status"] = "complete"
            atomic_json(proj / ".wf/revisions/R011.json", saved_r011)
            state = State(proj, ".wf").load()
            state.data.pop("active_revision_round", None)
            state.save()

            s24_ctx = Ctx(pipe, State(proj, ".wf").load(), proj, pipe.stage("S24_package_human_review"), {})
            closed_res = get_check("revision_rounds_closed")(s24_ctx)
            self.assertTrue(closed_res.ok, msg=closed_res.detail)


if __name__ == "__main__":
    unittest.main(verbosity=2)
