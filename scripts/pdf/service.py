"""PDF extraction orchestration, fallback, versioning, and atomic manifests."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from .backends.base import (
    BackendRunError,
    BackendUnavailable,
    EncryptedPDFError,
    InvalidPDFError,
    NoTextLayerError,
    PDFBackend,
)
from .backends.poppler_backend import PopplerBackend
from .backends.pymupdf_backend import PyMuPDFBackend
from .backends.pypdf_backend import PyPDFBackend
from .models import (
    AttemptRecord,
    Chapter,
    PDFDocumentModel,
    PDFExtractResult,
    PDFMetadata,
)
from .options import PDFExtractOptions
from .render import RenderResult, render_document


BACKEND_ORDER = ("pymupdf", "poppler", "pypdf")
EXTRACTOR_SCHEMA_VERSION = "1"
MANIFEST_SCHEMA_VERSION = 1
CITATION_FORMAT = "p. 印刷页码（PDF p. 物理页码）"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _backend_classes() -> dict[str, type[PDFBackend]]:
    return {
        "pymupdf": PyMuPDFBackend,
        "poppler": PopplerBackend,
        "pypdf": PyPDFBackend,
    }


def _backend_for(name: str) -> PDFBackend:
    return _backend_classes()[name]()


def _safe_component(value: str, *, fallback: str = "unknown", limit: int = 96) -> str:
    text = re.sub(r"[^\w\u3400-\u9fff.-]+", "-", str(value or "").strip())
    text = re.sub(r"[-_.]{2,}", "-", text).strip("-._")
    return text[:limit].rstrip("-._") or fallback


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _validate_source(source: Path) -> Path:
    try:
        resolved = source.expanduser().resolve(strict=True)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"PDF source does not exist: {source}") from exc
    if not resolved.is_file():
        raise ValueError(f"PDF source is not a file: {resolved}")
    if resolved.stat().st_size <= 0:
        raise ValueError(f"PDF source is empty: {resolved}")
    with resolved.open("rb") as handle:
        header = handle.read(1024)
    if b"%PDF-" not in header:
        raise ValueError(f"source does not look like a PDF document: {resolved}")
    return resolved


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _base_fingerprint(
    source_sha256: str,
    backend: str,
    backend_version: str,
    options: PDFExtractOptions,
) -> str:
    payload = {
        "extractor_schema_version": EXTRACTOR_SCHEMA_VERSION,
        "source_sha256": source_sha256,
        "backend": backend,
        "backend_version": backend_version,
        "include_tables": options.include_tables,
        "include_captions": options.include_captions,
        "cleanup": options.cleanup,
        "title_hint": options.title_hint,
        "author_hint": options.author_hint,
        "language_hint": options.language_hint,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:12]


def _unique_fingerprint(base: str) -> str:
    nonce = f"{datetime.now().isoformat()}:{uuid.uuid4().hex}".encode("utf-8")
    return hashlib.sha256(base.encode("utf-8") + nonce).hexdigest()[:12]


def _target_dir(
    output_root: Path,
    backend: str,
    backend_version: str,
    fingerprint: str,
) -> Path:
    extraction_root = output_root / "extractions"
    version = _safe_component(backend_version, fallback="unknown", limit=32)
    target = (
        extraction_root
        / f"{_safe_component(backend, fallback='auto', limit=24)}-{version}-{fingerprint}"
    ).resolve(strict=False)
    if not _is_relative_to(target, extraction_root.resolve(strict=False)):
        raise ValueError("unsafe PDF extraction target path")
    return target


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}-", suffix=".tmp", dir=str(path.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"JSON object expected: {path}")
    return data


def _claim_extraction_dir(
    output_root: Path,
    backend: str,
    backend_version: str,
    base_fingerprint: str,
    *,
    reextract: bool,
) -> tuple[Path, str, Path]:
    """Create a unique temporary extraction directory and return its target."""

    extraction_root = output_root / "extractions"
    extraction_root.mkdir(parents=True, exist_ok=True)
    for _attempt in range(20):
        fingerprint = (
            _unique_fingerprint(base_fingerprint)
            if reextract or _attempt > 0
            else base_fingerprint
        )
        target = _target_dir(output_root, backend, backend_version, fingerprint)
        if target.exists():
            continue
        temporary = Path(
            tempfile.mkdtemp(prefix=".tmp-pdf-", dir=str(extraction_root))
        )
        return temporary, fingerprint, target
    raise RuntimeError("could not allocate a unique PDF extraction version directory")


def _latest_path(output_root: Path) -> Path:
    return output_root / "latest.json"


def _result_from_manifest(
    manifest: dict[str, Any],
    *,
    output_root: Path,
) -> PDFExtractResult:
    attempts = [
        AttemptRecord(**item)
        for item in manifest.get("attempts", [])
        if isinstance(item, dict)
    ]
    return PDFExtractResult(
        source_path=str(manifest.get("source_path") or ""),
        source_sha256=str(manifest.get("source_sha256") or ""),
        output_root=str(output_root),
        extraction_status=str(manifest.get("extraction_status") or "failed"),
        structure_status=str(manifest.get("structure_status") or "degraded"),
        backend=manifest.get("backend_used"),
        backend_version=manifest.get("backend_version"),
        extraction_dir=manifest.get("extraction_dir"),
        content_path=manifest.get("content_path"),
        structure_path=manifest.get("structure_path"),
        manifest_path=manifest.get("manifest_path"),
        latest_path=manifest.get("latest_path") or str(_latest_path(output_root)),
        page_count=int(manifest.get("page_count", 0) or 0),
        text_page_count=int(manifest.get("text_page_count", 0) or 0),
        chapter_count=int(manifest.get("chapter_count", 0) or 0),
        table_count=int(manifest.get("table_count", 0) or 0),
        figure_caption_count=int(manifest.get("figure_caption_count", 0) or 0),
        outline_source=str(manifest.get("outline_source") or "none"),
        printed_page_labels=bool(manifest.get("printed_page_labels", False)),
        warnings=[str(item) for item in manifest.get("warnings", [])],
        attempts=attempts,
        error=manifest.get("error"),
    )


def _reuse_existing_success(
    target: Path,
    *,
    output_root: Path,
) -> PDFExtractResult | None:
    manifest_path = target / "manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        manifest = _read_json(manifest_path)
    except (OSError, ValueError):
        return None
    if manifest.get("extraction_status") not in {"success", "partial"}:
        return None
    return _result_from_manifest(manifest, output_root=output_root)


def _finalize_document(
    document: PDFDocumentModel, options: PDFExtractOptions | None = None
) -> None:
    if options is not None:
        if options.title_hint:
            document.metadata.title = options.title_hint.strip() or None
        if options.author_hint:
            document.metadata.author = options.author_hint.strip() or None
        if options.language_hint:
            document.metadata.language = options.language_hint.strip() or None
    if not document.metadata.page_count:
        document.metadata.page_count = len(document.pages)
    elif len(document.pages) < document.metadata.page_count:
        document.warnings.append(
            f"backend returned {len(document.pages)} pages for a "
            f"{document.metadata.page_count}-page document"
        )
    if document.structure_status not in {"structured", "degraded", "text_only"}:
        document.structure_status = "degraded"
    if not document.chapters and document.pages:
        document.chapters = [
            Chapter(
                id="ch-001",
                title=document.metadata.title or "PDF 文档",
                level=1,
                start_page=1,
                end_page=len(document.pages),
            )
        ]
        if document.outline_source == "none":
            document.outline_source = "none"


def _manifest_payload(
    *,
    source: Path,
    source_sha256: str,
    output_root: Path,
    options: PDFExtractOptions,
    backend_used: str,
    backend_version: str,
    extraction_status: str,
    structure_status: str,
    attempts: Sequence[AttemptRecord],
    started_at: str,
    completed_at: str,
    document: PDFDocumentModel | None = None,
    render: RenderResult | None = None,
    extraction_dir: Path | None = None,
    fingerprint: str | None = None,
    latest_path: Path | None = None,
    error: str | None = None,
    warnings: Sequence[str] = (),
    page_count_override: int | None = None,
) -> dict[str, Any]:
    page_count = (
        document.metadata.page_count or document.page_count
        if document
        else int(page_count_override or 0)
    )
    text_page_count = document.text_page_count if document else 0
    document_warnings = list(document.warnings) if document else []
    render_warnings = list(render.warnings) if render else []
    manifest = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "extractor_schema_version": EXTRACTOR_SCHEMA_VERSION,
        "source_path": str(source),
        "source_sha256": source_sha256,
        "output_root": str(output_root),
        "backend_requested": options.backend,
        "backend_used": backend_used,
        "backend_version": backend_version,
        "fingerprint": fingerprint,
        "started_at": started_at,
        "completed_at": completed_at,
        "extraction_status": extraction_status,
        "structure_status": structure_status,
        "outline_source": document.outline_source if document else "none",
        "printed_page_labels": bool(
            document and document.cleanup.get("printed_page_labels", True)
        ),
        "citation_format": CITATION_FORMAT,
        "page_count": page_count,
        "text_page_count": text_page_count,
        "chapter_count": len(document.chapters) if document else 0,
        "table_count": document.table_count if document else 0,
        "figure_caption_count": document.figure_caption_count if document else 0,
        "options": asdict(options),
        "attempts": [attempt.to_dict() for attempt in attempts],
        "warnings": document_warnings + render_warnings + list(warnings),
        "error": error,
        "extraction_dir": str(extraction_dir) if extraction_dir else None,
        "content_path": (
            str(extraction_dir / render.content_path)
            if extraction_dir and render
            else None
        ),
        "structure_path": (
            str(extraction_dir / render.structure_path)
            if extraction_dir and render
            else None
        ),
        "manifest_path": (
            str(extraction_dir / "manifest.json") if extraction_dir else None
        ),
        "latest_path": str(latest_path or _latest_path(output_root)),
    }
    if document:
        manifest["metadata"] = document.metadata.to_dict()
    if render:
        manifest["render"] = render.to_dict()
    return manifest


def _update_latest(output_root: Path, manifest: dict[str, Any]) -> Path:
    latest_path = _latest_path(output_root)
    extraction_path = manifest.get("extraction_dir")
    content_path = manifest.get("content_path")
    structure_path = manifest.get("structure_path")
    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "updated_at": _now(),
        "extraction_status": manifest.get("extraction_status"),
        "structure_status": manifest.get("structure_status"),
        "backend_used": manifest.get("backend_used"),
        "backend_version": manifest.get("backend_version"),
        "fingerprint": manifest.get("fingerprint"),
        "page_count": manifest.get("page_count"),
        "text_page_count": manifest.get("text_page_count"),
        "chapter_count": manifest.get("chapter_count"),
        "table_count": manifest.get("table_count"),
        "figure_caption_count": manifest.get("figure_caption_count"),
        "outline_source": manifest.get("outline_source"),
        "printed_page_labels": manifest.get("printed_page_labels"),
        "extraction_path": (
            Path(extraction_path).relative_to(output_root).as_posix()
            if extraction_path
            and _is_relative_to(Path(extraction_path), output_root)
            else extraction_path
        ),
        "manifest_path": manifest.get("manifest_path"),
        "content_path": content_path,
        "structure_path": structure_path,
        "error": manifest.get("error"),
    }
    _write_json_atomic(latest_path, payload)
    return latest_path


def _persist_success(
    *,
    source: Path,
    source_sha256: str,
    output_root: Path,
    options: PDFExtractOptions,
    document: PDFDocumentModel,
    attempts: Sequence[AttemptRecord],
    started_at: str,
) -> PDFExtractResult:
    base_fingerprint = _base_fingerprint(
        source_sha256, document.backend, document.backend_version, options
    )
    base_target = _target_dir(
        output_root, document.backend, document.backend_version, base_fingerprint
    )
    if not options.reextract:
        reused = _reuse_existing_success(base_target, output_root=output_root)
        if reused is not None:
            _update_latest(
                output_root,
                {
                    "extraction_status": reused.extraction_status,
                    "structure_status": reused.structure_status,
                    "backend_used": reused.backend,
                    "backend_version": reused.backend_version,
                    "fingerprint": base_fingerprint,
                    "extraction_dir": reused.extraction_dir,
                    "manifest_path": reused.manifest_path,
                    "content_path": reused.content_path,
                    "structure_path": reused.structure_path,
                    "error": None,
                },
            )
            return reused

    temporary, fingerprint, target = _claim_extraction_dir(
        output_root,
        document.backend,
        document.backend_version,
        base_fingerprint,
        reextract=options.reextract,
    )
    completed_at = _now()
    try:
        render = render_document(
            document,
            temporary,
            source_path=source,
            source_sha256=source_sha256,
            options=options,
            generated_at=completed_at,
        )
        extraction_status = (
            "success"
            if document.text_page_count >= document.metadata.page_count
            else "partial"
        )
        manifest = _manifest_payload(
            source=source,
            source_sha256=source_sha256,
            output_root=output_root,
            options=options,
            backend_used=document.backend,
            backend_version=document.backend_version,
            extraction_status=extraction_status,
            structure_status=document.structure_status,
            attempts=attempts,
            started_at=started_at,
            completed_at=completed_at,
            document=document,
            render=render,
            extraction_dir=target,
            fingerprint=fingerprint,
        )
        _write_json_atomic(temporary / "manifest.json", manifest)
        os.replace(temporary, target)
    except Exception:
        _remove_tree(temporary)
        raise

    _update_latest(output_root, manifest)
    return _result_from_manifest(manifest, output_root=output_root)


def _latest_extraction_is_successful(output_root: Path) -> bool:
    latest = _latest_path(output_root)
    if not latest.is_file():
        return False
    try:
        data = _read_json(latest)
    except (OSError, ValueError):
        return False
    if data.get("extraction_status") not in {"success", "partial"}:
        return False
    extraction_path = data.get("extraction_path")
    if not extraction_path:
        return True
    candidate = Path(str(extraction_path))
    if not candidate.is_absolute():
        candidate = output_root / candidate
    return candidate.is_dir()


def _persist_failure(
    *,
    source: Path,
    source_sha256: str,
    output_root: Path,
    options: PDFExtractOptions,
    backend_used: str,
    backend_version: str,
    extraction_status: str,
    structure_status: str,
    attempts: Sequence[AttemptRecord],
    started_at: str,
    error: str,
    warnings: Sequence[str] = (),
    page_count: int = 0,
) -> PDFExtractResult:
    completed_at = _now()
    base = _base_fingerprint(
        source_sha256, backend_used, backend_version, options
    )
    temporary, fingerprint, target = _claim_extraction_dir(
        output_root,
        backend_used,
        backend_version,
        base,
        reextract=True,
    )
    manifest = _manifest_payload(
        source=source,
        source_sha256=source_sha256,
        output_root=output_root,
        options=options,
        backend_used=backend_used,
        backend_version=backend_version,
        extraction_status=extraction_status,
        structure_status=structure_status,
        attempts=attempts,
        started_at=started_at,
        completed_at=completed_at,
        extraction_dir=target,
        fingerprint=fingerprint,
        latest_path=_latest_path(output_root),
        error=error,
        warnings=warnings,
        page_count_override=page_count,
    )
    try:
        _write_json_atomic(temporary / "manifest.json", manifest)
        os.replace(temporary, target)
    except Exception:
        _remove_tree(temporary)
        raise
    if not _latest_extraction_is_successful(output_root):
        _update_latest(output_root, manifest)
    return _result_from_manifest(manifest, output_root=output_root)


def _remove_tree(path: Path) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)


def _probe_page_count(backend: PDFBackend, source: Path) -> int:
    try:
        return max(0, int(backend.probe(source).page_count))
    except Exception:
        return 0


def extract_pdf(
    source: Path,
    output_root: Path,
    options: PDFExtractOptions | None = None,
) -> PDFExtractResult:
    """Extract one PDF and persist a versioned, atomically written result.

    Automatic mode tries PyMuPDF, Poppler, then pypdf. Unavailability, runtime
    failures, and missing text layers may fall through. Encrypted or invalid
    PDFs terminate the sequence because every backend would fail the same way.
    An explicitly selected backend never falls back.
    """

    options = options or PDFExtractOptions()
    source = _validate_source(Path(source))
    output_root = Path(output_root).expanduser().resolve(strict=False)
    output_root.mkdir(parents=True, exist_ok=True)
    source_sha256 = _sha256_file(source)
    started_at = _now()
    names = BACKEND_ORDER if options.backend == "auto" else (options.backend,)
    attempts: list[AttemptRecord] = []
    no_text_seen = False
    last_backend = "auto" if options.backend == "auto" else options.backend
    last_version = "unknown"
    terminal_error: str | None = None
    terminal_status = "failed"
    terminal_structure = "degraded"
    last_page_count = 0

    for backend_name in names:
        backend = _backend_for(backend_name)
        availability = backend.availability()
        last_backend = backend_name
        last_version = availability.version or "unknown"
        attempt_started = _now()
        if not availability.available:
            attempts.append(
                AttemptRecord(
                    backend=backend_name,
                    status="unavailable",
                    version=availability.version,
                    started_at=attempt_started,
                    completed_at=_now(),
                    error=availability.reason,
                )
            )
            if options.backend != "auto":
                terminal_error = availability.reason or "backend unavailable"
                break
            continue

        try:
            document = backend.extract(source, options)
            _finalize_document(document, options)
            attempts.append(
                AttemptRecord(
                    backend=backend_name,
                    status="success",
                    version=document.backend_version,
                    started_at=attempt_started,
                    completed_at=_now(),
                )
            )
            try:
                return _persist_success(
                    source=source,
                    source_sha256=source_sha256,
                    output_root=output_root,
                    options=options,
                    document=document,
                    attempts=attempts,
                    started_at=started_at,
                )
            except Exception as exc:
                terminal_error = f"failed to persist PDF extraction: {exc}"
                terminal_status = "failed"
                terminal_structure = document.structure_status
                break
        except NoTextLayerError as exc:
            last_page_count = max(last_page_count, _probe_page_count(backend, source))
            no_text_seen = True
            attempts.append(
                AttemptRecord(
                    backend=backend_name,
                    status="no_text_layer",
                    version=availability.version,
                    started_at=attempt_started,
                    completed_at=_now(),
                    error=str(exc),
                )
            )
            if options.backend != "auto":
                terminal_error = str(exc)
                terminal_status = "no_text_layer"
                terminal_structure = (
                    "degraded"
                    if backend_name in {"pymupdf", "poppler"}
                    else "text_only"
                )
                break
        except EncryptedPDFError as exc:
            last_page_count = max(last_page_count, _probe_page_count(backend, source))
            attempts.append(
                AttemptRecord(
                    backend=backend_name,
                    status="encrypted",
                    version=availability.version,
                    started_at=attempt_started,
                    completed_at=_now(),
                    error=str(exc),
                )
            )
            terminal_error = str(exc)
            terminal_status = "encrypted"
            terminal_structure = "degraded"
            break
        except InvalidPDFError as exc:
            last_page_count = max(last_page_count, _probe_page_count(backend, source))
            attempts.append(
                AttemptRecord(
                    backend=backend_name,
                    status="invalid",
                    version=availability.version,
                    started_at=attempt_started,
                    completed_at=_now(),
                    error=str(exc),
                )
            )
            terminal_error = str(exc)
            terminal_status = "failed"
            terminal_structure = "degraded"
            break
        except (BackendRunError, BackendUnavailable, OSError, ValueError) as exc:
            last_page_count = max(last_page_count, _probe_page_count(backend, source))
            attempts.append(
                AttemptRecord(
                    backend=backend_name,
                    status="failed",
                    version=availability.version,
                    started_at=attempt_started,
                    completed_at=_now(),
                    error=str(exc),
                )
            )
            if options.backend != "auto":
                terminal_error = str(exc)
                terminal_status = "failed"
                break
        except Exception as exc:
            last_page_count = max(last_page_count, _probe_page_count(backend, source))
            attempts.append(
                AttemptRecord(
                    backend=backend_name,
                    status="failed",
                    version=availability.version,
                    started_at=attempt_started,
                    completed_at=_now(),
                    error=str(exc),
                )
            )
            if options.backend != "auto":
                terminal_error = str(exc)
                terminal_status = "failed"
                break

    if no_text_seen and terminal_error is None:
        terminal_status = "no_text_layer"
        terminal_error = "no backend found an extractable text layer"
        terminal_structure = "text_only" if last_backend == "pypdf" else "degraded"
    elif terminal_error is None:
        terminal_error = "no usable PDF backend was available"
        terminal_status = "failed"

    return _persist_failure(
        source=source,
        source_sha256=source_sha256,
        output_root=output_root,
        options=options,
        backend_used=last_backend,
        backend_version=last_version,
        extraction_status=terminal_status,
        structure_status=terminal_structure,
        attempts=attempts,
        started_at=started_at,
        error=terminal_error,
        warnings=[],
        page_count=last_page_count,
    )


def probe_pdf_metadata(source: Path, backend: str = "auto") -> dict[str, Any]:
    """Read PDF metadata without rendering files, for CLI preflight use."""

    backend = str(backend or "auto").strip().lower()
    if backend not in {"auto", *BACKEND_ORDER}:
        raise ValueError(f"unsupported PDF backend: {backend}")
    source = _validate_source(Path(source))
    names = BACKEND_ORDER if backend == "auto" else (backend,)
    errors: list[str] = []
    for backend_name in names:
        selected = _backend_for(backend_name)
        availability = selected.availability()
        if not availability.available:
            errors.append(f"{backend_name}: {availability.reason}")
            if backend != "auto":
                break
            continue
        try:
            metadata = selected.probe(source)
        except EncryptedPDFError as exc:
            return {
                "status": "encrypted",
                "backend": backend_name,
                "backend_version": availability.version,
                "metadata": PDFMetadata(encrypted=True).to_dict(),
                "title": None,
                "author": None,
                "page_count": 0,
                "error": str(exc),
            }
        except InvalidPDFError as exc:
            return {
                "status": "failed",
                "backend": backend_name,
                "backend_version": availability.version,
                "metadata": {},
                "title": None,
                "author": None,
                "page_count": 0,
                "error": str(exc),
            }
        except (BackendRunError, BackendUnavailable, OSError, ValueError) as exc:
            errors.append(f"{backend_name}: {exc}")
            if backend != "auto":
                break
            continue
        return {
            "status": "success",
            "backend": backend_name,
            "backend_version": availability.version,
            "metadata": metadata.to_dict(),
            "title": metadata.title,
            "author": metadata.author,
            "page_count": metadata.page_count,
            "encrypted": metadata.encrypted,
            "error": None,
        }
    return {
        "status": "failed",
        "backend": backend,
        "backend_version": None,
        "metadata": {},
        "title": None,
        "author": None,
        "page_count": 0,
        "error": "; ".join(errors) or "no usable PDF backend was available",
    }


def doctor() -> list[dict[str, Any]]:
    """Return availability and capability information for every backend."""

    result: list[dict[str, Any]] = []
    for name in BACKEND_ORDER:
        try:
            item = _backend_for(name).availability().to_dict()
        except Exception as exc:
            item = {
                "backend": name,
                "available": False,
                "version": None,
                "executable": None,
                "reason": str(exc),
                "capabilities": {},
            }
        item.setdefault("name", name)
        result.append(item)
    return result
