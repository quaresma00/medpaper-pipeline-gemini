"""Freeze and verify the exact submission package presented to the final reviewer."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import stat
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath


FREEZE_REL = "08_submission/package_review_freeze.json"
MANIFEST_REL = "08_submission/bundle/manifest.json"
EVIDENCE_REL = "08_submission/evidence/evidence_manifest.json"
PACKAGE_DIRS_LEDGER = ".wf/journal_package_dirs.json"
RESERVED_SUBMISSION_SUBDIRS = frozenset({
    "bundle",
    "integration",
    "releases",
    "cache",
    "evidence",
    "final_copy",
    "journal_archives",
    "previews",
})
WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
REQUIRED_EVIDENCE = (
    "08_submission/target_journal.json",
    "08_submission/guidelines_extract.md",
    "08_submission/docx_style.json",
    "08_submission/submission_qc.md",
    "08_submission/package_content_baseline.json",
)
OPTIONAL_EVIDENCE = (
    "08_submission/journal_context.json",
    "07_manuscript/scientific_master_freeze.json",
    "08_submission/integration/journal_workspace.json",
    "08_submission/integration/full_manuscript.md",
    "08_submission/integration/supplementary_methods.md",
    "08_submission/integration/title_page.md",
    "08_submission/integration/statements.md",
    "08_submission/cover_letter.md",
    "05_figures/legends.md",
    "04_tables/table_captions.md",
)


def _safe_path(project: Path, raw: str) -> tuple[str, Path]:
    rel = PurePosixPath(str(raw).replace("\\", "/"))
    if rel.is_absolute() or not rel.parts or ".." in rel.parts:
        raise ValueError(f"unsafe project-relative path: {raw}")
    normalized = rel.as_posix()
    path = project.joinpath(*rel.parts).resolve()
    try:
        path.relative_to(project.resolve())
    except ValueError as exc:
        raise ValueError(f"path leaves the project directory: {raw}") from exc
    return normalized, path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def expected_files(project: Path, *, require_exists: bool = True) -> dict[str, Path]:
    """Return actual upload files only. Caches and working sources are not uploads."""
    project = project.resolve()
    files: dict[str, Path] = {}
    try:
        manifest = json.loads((project / MANIFEST_REL).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{MANIFEST_REL} is invalid JSON: {exc}") from exc
    for item in manifest.get("items", []):
        if item.get("upload", True) is False:
            continue
        normalized, path = _safe_path(project, str(item.get("file", "")))
        if not normalized.startswith("08_submission/bundle/"):
            raise ValueError(f"upload must be inside bundle: {normalized}")
        if path.name in {"manifest.json", "SUBMISSION_CHECKLIST.md"}:
            continue  # legacy handoff metadata is never uploaded
        if normalized == "08_submission/bundle/upload_manifest.json":
            raise ValueError("upload_manifest.json is reserved release metadata, not an upload filename")
        if normalized in files:
            raise ValueError(f"duplicate upload: {normalized}")
        if require_exists and not path.is_file():
            raise ValueError(f"manifest item missing: {normalized}")
        files[normalized] = path
    if not files:
        raise ValueError("no actual upload files in manifest")
    return dict(sorted(files.items()))


def sync_evidence(project: Path) -> dict:
    """Refresh backstage locations without changing the approved upload identity."""
    records = []
    candidates = [*REQUIRED_EVIDENCE, *OPTIONAL_EVIDENCE,
                  "08_submission/submission_requirements.json", "08_submission/portal_fields.json"]
    from .journalcontext import enabled,current,CONTEXT
    if enabled(project):
        context=current(project)
        candidates.extend(source[field] for source in context["sources"].values() for field in ("raw","text"))
    for rel in candidates:
        path = project / rel
        if path.is_file():
            records.append({"path": rel, "sha256": _sha256(path)})
    # Requirement content matters to the audit, but its refresh is not an author revision.
    context = [row for row in records if row["path"] in {
        "08_submission/target_journal.json", "08_submission/guidelines_extract.md",
        "08_submission/submission_requirements.json", "08_submission/docx_style.json", CONTEXT}]
    payload = {"schema_version": 1, "files": records,
               "guideline_cache": "08_submission/cache/",
               "audit_context_id": hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest().upper()}
    from .readiness import atomic_json
    atomic_json(project / EVIDENCE_REL, payload)
    return payload


def build_freeze(project: Path) -> dict:
    files = expected_files(project)
    records = [
        {"path": rel, "sha256": _sha256(path), "size": path.stat().st_size}
        for rel, path in files.items()
    ]
    freeze_id = hashlib.sha256(
        json.dumps(records, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest().upper()
    return {
        "schema_version": 2,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "freeze_id": freeze_id,
        "algorithm": "SHA-256",
        "files": records,
    }


def _raw_journal_name(project: Path) -> str:
    target_path = project / "08_submission/target_journal.json"
    ctx_path = project / "08_submission/journal_context.json"
    man_path = project / MANIFEST_REL
    name = ""
    if target_path.is_file():
        try:
            data = json.loads(target_path.read_text(encoding="utf-8"))
            ident = data.get("identity") if isinstance(data.get("identity"), dict) else {}
            name = str(
                data.get("journal")
                or data.get("journal_name")
                or ident.get("journal")
                or data.get("name")
                or data.get("title")
                or data.get("short_name")
                or ""
            ).strip()
        except (OSError, ValueError, TypeError):
            name = ""
    if not name and ctx_path.is_file():
        try:
            cdata = json.loads(ctx_path.read_text(encoding="utf-8"))
            cident = cdata.get("identity") if isinstance(cdata.get("identity"), dict) else {}
            name = str(cident.get("journal") or cdata.get("journal") or "").strip()
        except (OSError, ValueError, TypeError):
            name = ""
    if not name and man_path.is_file():
        try:
            mdata = json.loads(man_path.read_text(encoding="utf-8"))
            name = str(mdata.get("journal") or "").strip()
        except (OSError, ValueError, TypeError):
            name = ""
    return name


def _journal_slug(project: Path) -> str:
    name = _raw_journal_name(project)
    slug = re.sub(r"[^A-Za-z0-9]+", "_", name or "Target_Journal").strip("_")[:48]
    return slug or "Target_Journal"


def journal_package_dir_name(project: Path) -> str | None:
    """Return a filesystem-safe, human-readable folder name matching the chosen journal name."""
    raw = _raw_journal_name(project)
    if not raw:
        return None
    cleaned = re.sub(r"\s*:\s*", " - ", raw)
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")[:80].strip(" .")
    if not cleaned:
        return None
    if cleaned.upper() in WINDOWS_RESERVED_NAMES or cleaned.casefold() in RESERVED_SUBMISSION_SUBDIRS:
        cleaned = f"{cleaned} Package"
    return cleaned


def resolve_journal_package_dir(project: Path) -> Path | None:
    project = project.resolve()
    folder_name = journal_package_dir_name(project)
    if not folder_name:
        return None
    _, resolved = _safe_path(project, f"08_submission/{folder_name}")
    return resolved


def registered_journal_package_dirs(project: Path) -> set[str]:
    """Return project-relative prefixes (with trailing '/') of managed journal package mirror folders."""
    project = project.resolve()
    prefixes: set[str] = set()
    ledger = project / PACKAGE_DIRS_LEDGER
    if ledger.is_file():
        try:
            rows = json.loads(ledger.read_text(encoding="utf-8"))
            if isinstance(rows, list):
                for item in rows:
                    if isinstance(item, str) and item.startswith("08_submission/"):
                        prefixes.add(item.rstrip("/") + "/")
        except (OSError, ValueError):
            pass
    current_dir = resolve_journal_package_dir(project)
    if current_dir is not None:
        prefixes.add(current_dir.relative_to(project).as_posix().rstrip("/") + "/")
    return prefixes


def sync_journal_package_dir(project: Path) -> Path | None:
    """Mirror the latest uploadable submission files into 08_submission/<Journal Name>/."""
    project = project.resolve()
    pkg_dir = resolve_journal_package_dir(project)
    if pkg_dir is None:
        return None
    files = expected_files(project, require_exists=True)
    pkg_dir.mkdir(parents=True, exist_ok=True)
    wanted: set[str] = set()
    for rel, src in files.items():
        sub_rel = PurePosixPath(rel).relative_to("08_submission/bundle").as_posix()
        wanted.add(sub_rel)
        dest = pkg_dir / Path(sub_rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            try:
                dest.chmod(dest.stat().st_mode | stat.S_IWUSR | stat.S_IRUSR)
            except OSError:
                pass
        shutil.copy2(src, dest)
        try:
            dest.chmod(dest.stat().st_mode | stat.S_IWUSR | stat.S_IRUSR)
        except OSError:
            pass
    # Remove any stale files or empty subdirectories from previous package builds of this journal
    for existing in sorted(pkg_dir.rglob("*"), reverse=True):
        if existing.is_file():
            ex_rel = existing.relative_to(pkg_dir).as_posix()
            if ex_rel not in wanted:
                try:
                    existing.chmod(existing.stat().st_mode | stat.S_IWUSR)
                except OSError:
                    pass
                existing.unlink()
        elif existing.is_dir():
            try:
                next(existing.iterdir())
            except StopIteration:
                existing.rmdir()
    rel_dir = pkg_dir.relative_to(project).as_posix()
    ledger = project / PACKAGE_DIRS_LEDGER
    recorded: set[str] = set()
    if ledger.is_file():
        try:
            data = json.loads(ledger.read_text(encoding="utf-8"))
            if isinstance(data, list):
                recorded.update(x for x in data if isinstance(x, str))
        except (OSError, ValueError):
            pass
    if rel_dir not in recorded:
        recorded.add(rel_dir)
        from .readiness import atomic_json
        atomic_json(ledger, sorted(recorded))
    return pkg_dir


def verify_journal_package_dir(project: Path, expected_dir_rel: str | None = None) -> list[str]:
    """Verify 08_submission/<Journal Name>/ holds the exact latest upload files."""
    project = project.resolve()
    if expected_dir_rel:
        _, pkg_dir = _safe_path(project, expected_dir_rel)
    else:
        pkg_dir = resolve_journal_package_dir(project)
    if pkg_dir is None:
        return []
    rel_label = pkg_dir.relative_to(project).as_posix()
    if not pkg_dir.is_dir():
        return [f"journal package folder missing: {rel_label}"]
    try:
        files = expected_files(project, require_exists=True)
    except (OSError, ValueError) as exc:
        return [str(exc)]
    problems: list[str] = []
    wanted: dict[str, Path] = {}
    for rel, src in files.items():
        sub_rel = PurePosixPath(rel).relative_to("08_submission/bundle").as_posix()
        wanted[sub_rel] = src
        dest = pkg_dir / Path(sub_rel)
        if not dest.is_file():
            problems.append(f"{rel_label}: missing latest upload file {sub_rel}")
        elif _sha256(dest) != _sha256(src):
            from .determinism import content_sha256
            if content_sha256(dest) != content_sha256(src):
                problems.append(f"{rel_label}/{sub_rel}: out of sync with latest submission build")
    observed = {p.relative_to(pkg_dir).as_posix() for p in pkg_dir.rglob("*") if p.is_file() and not p.name.startswith("~$")}
    extras = sorted(observed - set(wanted))
    if extras:
        problems.append(f"{rel_label}: unexpected stale/non-upload file(s): {', '.join(extras[:5])}")
    return problems


def _resolve_release_dir(project: Path, freeze_id: str) -> Path:
    slug = _journal_slug(project)
    releases_root = project / "08_submission/releases"
    if releases_root.is_dir():
        for child in sorted(releases_root.iterdir()):
            if not child.is_dir() or not child.name.startswith(f"{slug}_"):
                continue
            manifest = child / "upload_manifest.json"
            if manifest.is_file():
                try:
                    if json.loads(manifest.read_text(encoding="utf-8")).get("freeze_id") == freeze_id:
                        return child
                except (OSError, ValueError):
                    pass
    stamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S")
    base = releases_root / f"{slug}_{stamp}"
    if base.exists():
        return releases_root / f"{slug}_{stamp}_{freeze_id[:6]}"
    return base


def write_freeze(project: Path, output: Path | None = None) -> Path:
    project = project.resolve()
    output = (output or project.joinpath(*PurePosixPath(FREEZE_REL).parts)).resolve()
    try:
        output.relative_to(project)
    except ValueError as exc:
        raise ValueError("freeze manifest must remain inside the project directory") from exc
    payload = build_freeze(project)
    release = _resolve_release_dir(project, payload["freeze_id"])
    release.mkdir(parents=True, exist_ok=True)
    for record in payload["files"]:
        source = project / record["path"]
        relative = Path(record["path"]).relative_to("08_submission/bundle")
        destination = release / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if _sha256(destination) != record["sha256"]:
                raise ValueError(f"existing immutable release has drifted: {destination}")
        else:
            shutil.copy2(source, destination)
        destination.chmod(destination.stat().st_mode & ~stat.S_IWUSR & ~stat.S_IWGRP & ~stat.S_IWOTH)
    payload["release_dir"] = release.relative_to(project).as_posix()
    pkg_dir = sync_journal_package_dir(project)
    if pkg_dir is not None:
        payload["journal_package_dir"] = pkg_dir.relative_to(project).as_posix()
    release_manifest = release / "upload_manifest.json"
    if not release_manifest.exists():
        release_manifest.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        release_manifest.chmod(release_manifest.stat().st_mode & ~stat.S_IWUSR & ~stat.S_IWGRP & ~stat.S_IWOTH)
    sync_evidence(project)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return output


def verify_freeze(project: Path, freeze: Path | None = None) -> tuple[bool, list[str], int]:
    project = project.resolve()
    freeze = (freeze or project.joinpath(*PurePosixPath(FREEZE_REL).parts)).resolve()
    try:
        payload = json.loads(freeze.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False, [f"{FREEZE_REL} missing"], 0
    except json.JSONDecodeError as exc:
        return False, [f"{FREEZE_REL} invalid JSON: {exc}"], 0

    problems: list[str] = []
    if payload.get("schema_version") != 2 or payload.get("algorithm") != "SHA-256":
        problems.append("legacy/malformed freeze: return to S24 to confirm an upload-only read-only release")
    records = payload.get("files")
    if not isinstance(records, list):
        return False, problems + ["freeze manifest has no files list"], 0
    expected_freeze_id = hashlib.sha256(
        json.dumps(records, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest().upper()
    if payload.get("freeze_id") != expected_freeze_id:
        problems.append("freeze_id does not match the frozen file records")

    recorded: dict[str, dict] = {}
    for item in records:
        if not isinstance(item, dict) or not item.get("path"):
            problems.append("freeze manifest contains a malformed file record")
            continue
        rel = str(item["path"]).replace("\\", "/")
        if rel in recorded:
            problems.append(f"duplicate freeze record: {rel}")
        recorded[rel] = item
    try:
        expected = expected_files(project)
    except (OSError, ValueError) as exc:
        return False, problems + [str(exc)], len(recorded)

    added = sorted(set(expected) - set(recorded))
    removed = sorted(set(recorded) - set(expected))
    if added:
        problems.append("not frozen: " + ", ".join(added[:8]))
    if removed:
        problems.append("frozen file now absent: " + ", ".join(removed[:8]))
    for rel in sorted(set(expected) & set(recorded)):
        item = recorded[rel]
        path = expected[rel]
        if item.get("size") != path.stat().st_size or item.get("sha256") != _sha256(path):
            from .presentationdelta import covered
            from .determinism import content_sha256
            original = project / str(payload.get("release_dir", "")) / Path(rel).relative_to("08_submission/bundle")
            same_container = original.is_file() and content_sha256(original) == content_sha256(path)
            if not same_container and not covered(project, rel, str(item.get("sha256", "")), _sha256(path)):
                problems.append(f"changed after user confirmation: {rel}")
    actual_release = str(payload.get("release_dir", "")).replace("\\", "/").strip("/")
    fid = str(payload.get("freeze_id", ""))
    valid_folder = bool(re.fullmatch(r"08_submission/releases/(?:" + re.escape(fid) + r"|[A-Za-z0-9_.-]+_\d{8}_\d{6}(?:_[A-Fa-f0-9]{6})?)", actual_release))
    if not valid_folder:
        problems.append("release directory does not match upload identity or journal+timestamp release convention")
        return False, problems, len(recorded)
    expected_release = actual_release
    _, release = _safe_path(project, expected_release)
    release_names = {"upload_manifest.json"}
    for rel, item in recorded.items():
        try:
            relative = PurePosixPath(rel).relative_to("08_submission/bundle")
        except ValueError:
            problems.append(f"not an upload record: {rel}")
            continue
        release_names.add(relative.as_posix())
        _, path = _safe_path(project, f"{expected_release}/{relative}")
        if not path.is_file() or _sha256(path) != item.get("sha256"):
            problems.append(f"immutable release missing or changed: {relative}")
        elif path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH):
            problems.append(f"release is no longer read-only: {relative}")
    observed = {p.relative_to(release).as_posix() for p in release.rglob("*") if p.is_file()}
    if observed != release_names:
        problems.append("release has missing or unexpected files")
    manifest = release / "upload_manifest.json"
    if manifest.is_file():
        try:
            saved = json.loads(manifest.read_text(encoding="utf-8"))
            if saved.get("files") != records or saved.get("freeze_id") != payload.get("freeze_id"):
                problems.append("release upload manifest does not match the confirmed files")
            if manifest.stat().st_mode & stat.S_IWUSR:
                problems.append("release upload manifest is writable")
        except (OSError, ValueError) as exc:
            problems.append(f"release upload manifest invalid: {exc}")
    if payload.get("journal_package_dir"):
        problems.extend(verify_journal_package_dir(project, str(payload["journal_package_dir"])))
    return not problems, problems, len(recorded)
