"""Cited prior-study numbers require a real, registered, identity-checked full text."""
import json
import re
from .packagefreeze import _safe_path, _sha256
from .readiness import load


def _external_comparison_headings(project) -> set[str]:
    accepted = {"introduction", "background", "discussion"}
    try:
        from .journalspec import aliases, load as load_target
        for canonical, mapped in aliases(load_target(project)).items():
            if canonical.strip().casefold() in {"introduction", "discussion"} and str(mapped).strip():
                accepted.add(str(mapped).strip().casefold())
    except Exception:
        pass
    return accepted


def _extract_intro_discussion(text: str, project) -> str:
    """For assembled full_manuscript.md, inspect only # Introduction and # Discussion chapters."""
    target_h1s = _external_comparison_headings(project)
    headings = list(re.finditer(r"(?m)^\s{0,3}#\s+([^#\n].*?)\s*#*\s*$", text))
    if not headings:
        return text
    chunks = []
    for idx, m in enumerate(headings):
        title = m.group(1).strip().casefold()
        if title in target_h1s:
            end = headings[idx + 1].start() if idx + 1 < len(headings) else len(text)
            chunks.append(text[m.end():end])
    return "\n\n".join(chunks)


def _blank_preserving_newlines(text: str, target: str) -> str:
    if not target or target not in text:
        return text
    replacement = re.sub(r"[^\n]", " ", target)
    return text.replace(target, replacement)


def mask(project, rel, text):
    from .benchmark import text_of
    from .checks.refs import citekeys
    from .checks.numbers import _offenders, _scrub, load_allowlist, NUM_RE
    from .manuscript_sentences import split_prose_sentences
    from .refproof import validate_local_proof
    from pubmed.identity import errors
    folder = "08_submission/integration" if rel.startswith("08_submission/") else "07_manuscript"
    file = project / folder / "claim_bindings.json"
    binding_doc = json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {}
    rows = binding_doc.get("source_claims", []) if isinstance(binding_doc, dict) else []
    selected = [r for r in rows if r.get("path") == rel]
    problems = []
    result = text
    if selected:
        library = {r["citekey"]: r for r in load(project, "06_refs/library.json")["entries"]}
        records = {r["citekey"]: r for r in load(project, "06_refs/fulltext/retrieval_manifest.json")["retrievals"]}
        ok, defects, _ = validate_local_proof(project, required_keys={r.get("citekey") for r in selected})
        if not ok:
            return text, ["Cited numeric source identity: " + "; ".join(defects[:3])]
        for row in selected:
            key = row.get("citekey")
            passage = row.get("text", "")
            excerpt = row.get("excerpt", "")
            record = records.get(key, {})
            try:
                fullrel, path = _safe_path(project, row.get("fulltext", ""))
                if (not passage or passage not in text or key not in citekeys(passage)
                        or not row.get("locator") or len(str(row.get("support", ""))) < 20
                        or not fullrel.startswith("06_refs/fulltext/") or record.get("fulltext") != fullrel
                        or record.get("access") not in {"oa", "authorized"} or not path.is_file()
                        or _sha256(path).casefold() != str(row.get("sha256", "")).casefold()
                        or _sha256(path).casefold() != str(record.get("sha256", "")).casefold()):
                    raise ValueError("exact cited passage/full-text location/access/hash/support required")
                identity = errors(library[key], path, record)
                if identity:
                    raise ValueError("; ".join(identity))
                norm = lambda s: re.sub(r"\s+", " ", s).strip()
                if len(excerpt) < 12 or norm(excerpt) not in norm(text_of(path)):
                    raise ValueError("excerpt absent from actual original source")
                source_numbers = {m[1].replace("−", "-") for m in NUM_RE.finditer(_scrub(excerpt))}
                claim_numbers = {m[1].replace("−", "-") for m in NUM_RE.finditer(_scrub(passage))}
                if not claim_numbers or not claim_numbers.issubset(source_numbers):
                    raise ValueError("cited numbers absent from located original excerpt; no free numeric whitelist")
                result = _blank_preserving_newlines(result, passage)
            except (OSError, ValueError, KeyError) as exc:
                problems.append(f"{key}: {exc}")
    # Numeric comparisons attributed to others cannot pass because their numbers happen
    # to occur in our own analysis. Author/year-only prose, verified protocol design constants,
    # and our own bound study claims in adjacent sentences are not external comparisons.
    if rel.endswith(("discussion.md", "introduction.md", "full_manuscript.md")):
        scan_scope = _extract_intro_discussion(result, project) if rel.endswith("full_manuscript.md") else result
        own_claims = binding_doc.get("claims", []) if isinstance(binding_doc, dict) else []
        for crow in own_claims:
            if isinstance(crow, dict) and crow.get("path") == rel and isinstance(crow.get("text"), str):
                scan_scope = _blank_preserving_newlines(scan_scope, crow["text"])
        allowed_constants = load_allowlist(project)
        for sent in split_prose_sentences(scan_scope):
            if citekeys(sent) and _offenders(sent, set(), set(), allowed_constants):
                problems.append("Numeric cited comparison needs its exact source_claims binding: " + sent[:100])
    return result, problems
