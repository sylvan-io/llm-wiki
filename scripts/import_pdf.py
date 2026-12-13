#!/usr/bin/env python3
"""Import local text-layer PDF books into an initialized LLM Wiki."""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import mimetypes
import shutil
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

REQUIRED_ROOT_PATHS = (
    "AGENTS.md",
    "raw",
    "wiki/index.md",
    "wiki/log.md",
)
BACKENDS = ("auto", "pymupdf", "poppler", "pypdf")
SOURCE_TYPES = ("book", "document", "paper")


def sha256_file(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def json_safe(value: Any) -> Any:
    if dataclasses.is_dataclass(value):
        return json_safe(dataclasses.asdict(value))
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def single_line(value: str | None) -> str:
    return " ".join(str(value or "").split())


def validate_root(root: Path) -> Path:
    resolved = root.expanduser().resolve(strict=False)
    missing = [name for name in REQUIRED_ROOT_PATHS if not (resolved / name).exists()]
    if missing:
        raise ValueError(
            f"知识库尚未初始化或结构不完整: {resolved}; 缺少: {', '.join(missing)}"
        )
    return resolved


def collect_pdfs(inputs: list[Path]) -> list[Path]:
    collected: set[Path] = set()
    for item in inputs:
        path = item.expanduser().resolve(strict=False)
        if not path.exists():
            raise ValueError(f"输入路径不存在: {path}")
        if path.is_dir():
            for candidate in path.rglob("*"):
                if candidate.is_file() and candidate.suffix.lower() == ".pdf":
                    collected.add(candidate.resolve())
            continue
        if not path.is_file():
            raise ValueError(f"输入路径不是文件或目录: {path}")
        if path.suffix.lower() != ".pdf":
            raise ValueError(f"文件输入必须使用 .pdf 扩展名: {path}")
        collected.add(path)
    return sorted(collected)


def load_pdf_service():
    try:
        from pdf import service
    except Exception as exc:  # Import errors are reported through the CLI.
        raise RuntimeError(f"无法加载 scripts/pdf/service.py: {exc}") from exc
    return service


def backend_available(item: dict[str, Any]) -> bool:
    for key in ("available", "installed", "ready", "ok"):
        if key in item:
            return bool(item[key])
    status = single_line(str(item.get("status", ""))).casefold()
    return status in {"available", "installed", "ready", "ok", "success"}


def doctor_report() -> tuple[list[dict[str, Any]], int]:
    try:
        service = load_pdf_service()
        backends = service.doctor()
    except Exception as exc:
        return [{"name": "service", "available": False, "error": str(exc)}], 1
    if not isinstance(backends, list):
        return [{"name": "service", "available": False, "error": "doctor() 必须返回 list[dict]"}], 1
    normalized: list[dict[str, Any]] = []
    for item in backends:
        if not isinstance(item, dict):
            continue
        enriched = dict(item)
        enriched.setdefault(
            "name",
            single_line(str(item.get("backend") or item.get("name") or "unknown")),
        )
        normalized.append(enriched)
    available = sum(backend_available(item) for item in normalized)
    return normalized, 0 if available else 1


def print_doctor(report: list[dict[str, Any]], as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    print("PDF extraction backends:")
    for backend in report:
        name = single_line(str(backend.get("name") or backend.get("backend") or "unknown"))
        status = "available" if backend_available(backend) else "unavailable"
        version = single_line(str(backend.get("version") or ""))
        detail = single_line(
            str(
                backend.get("executable")
                or backend.get("path")
                or backend.get("reason")
                or backend.get("error")
                or backend.get("message")
                or ""
            )
        )
        suffix = " | ".join(value for value in (version, detail) if value)
        print(f"  [{status}] {name}" + (f" | {suffix}" if suffix else ""))
    if not any(backend_available(item) for item in report):
        print("No usable PDF extraction backend was found.", file=sys.stderr)


def nested_value(data: dict[str, Any], keys: tuple[str, ...]) -> str:
    containers: list[dict[str, Any]] = [data]
    for container_name in ("metadata", "info", "pdf"):
        nested = data.get(container_name)
        if isinstance(nested, dict):
            containers.append(nested)
    for container in containers:
        for key in keys:
            value = container.get(key)
            if value is not None and str(value).strip():
                return single_line(str(value))
    return ""


def probe_metadata(source: Path, backend: str) -> tuple[dict[str, Any], str | None]:
    try:
        service = load_pdf_service()
        result = service.probe_pdf_metadata(source, backend=backend)
    except Exception as exc:
        return {}, f"PDF 元数据探测失败: {exc}"
    if not isinstance(result, dict):
        return {}, "PDF 元数据探测未返回对象"
    return result, None


def build_staged_inputs(
    source: Path,
    *,
    bundle_dir: Path,
    backend: str,
    title_override: str | None,
    author_override: str | None,
    published_override: str | None,
    language_override: str | None,
    source_type: str,
    captured_at: str,
) -> tuple[dict[str, Any], list[str]]:
    content_hash = sha256_file(source)
    short_hash = content_hash[:16]
    source_key = f"local-pdf-{short_hash}"
    capture_id = f"{datetime.now().strftime('%Y%m%dT%H%M%S')}_{content_hash[:8]}"
    probe, probe_warning = probe_metadata(source, backend)
    warnings = [probe_warning] if probe_warning else []

    probed_title = nested_value(probe, ("title",))
    probed_author = nested_value(probe, ("author", "authors"))
    probed_published = nested_value(
        probe, ("published_at", "published", "publication_date", "date", "creation_date")
    )
    probed_language = nested_value(probe, ("language", "lang"))

    if title_override:
        title = title_override
        title_source = "cli"
    elif probed_title:
        title = probed_title
        title_source = "pdf_metadata"
    else:
        title = source.stem
        title_source = "filename"

    if author_override:
        author = author_override
        author_source = "cli"
    elif probed_author:
        author = probed_author
        author_source = "pdf_metadata"
    else:
        author = None
        author_source = "unknown"

    published = published_override or probed_published or None
    language = language_override or probed_language or None

    bundle_dir.mkdir(parents=True, exist_ok=False)
    destination_pdf = bundle_dir / "document.pdf"
    shutil.copy2(source, destination_pdf)

    metadata = {
        "schema_version": 2,
        "platform": "local",
        "content_type": "pdf",
        "captured_at": captured_at,
        "pdf": {
            "external_id": content_hash,
            "title": title,
            "author": author,
            "published_at": published,
            "language": language,
            "source_path": str(source),
            "original_filename": source.name,
            "backend_requested": backend,
            "probe": probe,
        },
    }
    metadata_path = bundle_dir / "metadata.json"
    write_json(metadata_path, metadata)

    files = []
    for path, role in ((destination_pdf, "primary"), (metadata_path, "metadata")):
        files.append(
            {
                "path": path.name,
                "role": role,
                "sha256": sha256_file(path),
                "content_type": mimetypes.guess_type(path.name)[0]
                or ("application/pdf" if path == destination_pdf else "application/json"),
                "size": path.stat().st_size,
            }
        )

    bundle = {
        "schema_version": 2,
        "bundle_id": capture_id,
        "capture_id": capture_id,
        "source_key": source_key,
        "platform": "local",
        "content_type": "pdf",
        "source_type": source_type,
        "external_id": content_hash,
        "title": title,
        "author": author,
        "canonical_url": "",
        "published_at": published,
        "captured_at": captured_at,
        "primary_path": "document.pdf",
        "content_hash": content_hash,
        "files": files,
        "derived": [],
        "warnings": warnings,
        "pdf": {
            "original_filename": source.name,
            "source_path": str(source),
            "title_source": title_source,
            "author_source": author_source,
            "language": language,
            "backend_requested": backend,
            "probe": probe,
        },
    }
    write_json(bundle_dir / "bundle.json", bundle)
    return bundle, warnings


def print_import_report(report: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(json_safe(report), ensure_ascii=False, indent=2))
        return
    if report.get("batch_dir"):
        print(f"PDF batch: {report['batch_dir']}")
    for item in report.get("results", []):
        print(f"[{item.get('status', 'unknown')}] {item.get('source_key') or item.get('bundle')}")
        for label, key in (
            ("原始文件", "path"),
            ("来源页", "source_page"),
            ("派生文本", "derived_path"),
            ("编译队列", "queue"),
            ("提取状态", "extraction_status"),
            ("结构状态", "structure_status"),
            ("提取后端", "extraction_backend"),
        ):
            if item.get(key):
                print(f"  {label}: {item[key]}")
        if item.get("error"):
            print(f"  错误: {item['error']}")
    for warning in report.get("warnings", []):
        print(f"warning: {warning}", file=sys.stderr)
    if "imported" in report:
        print(
            f"汇总: imported={report.get('imported', 0)}, "
            f"skipped={report.get('skipped', 0)}, failed={report.get('failed', 0)}"
        )


def explicit_backend_error(backend: str) -> str | None:
    if backend == "auto":
        return None
    try:
        report = load_pdf_service().doctor()
    except Exception as exc:
        return f"无法检查 PDF 后端 {backend}: {exc}"
    for item in report:
        name = single_line(str(item.get("backend") or item.get("name") or ""))
        if name == backend:
            if backend_available(item):
                return None
            reason = single_line(
                str(item.get("reason") or item.get("error") or "backend unavailable")
            )
            return f"指定的 PDF 后端不可用: {backend}: {reason}"
    return f"未知的 PDF 后端: {backend}"


def run_import(args: argparse.Namespace) -> int:
    if args.root is None:
        print("error: 导入 PDF 时必须指定 --root", file=sys.stderr)
        return 2
    if not args.pdfs:
        print("error: 至少需要一个 PDF 文件或目录", file=sys.stderr)
        return 2
    backend_error = explicit_backend_error(args.backend)
    if backend_error:
        print(f"error: {backend_error}", file=sys.stderr)
        return 2
    try:
        root = validate_root(args.root)
        pdfs = collect_pdfs(args.pdfs)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not pdfs:
        print("error: 输入目录中没有 PDF 文件", file=sys.stderr)
        return 2
    if len(pdfs) > 1 and any((args.title, args.author, args.published)):
        print(
            "error: 多个 PDF 输入时不能使用 --title、--author 或 --published；"
            "请逐个导入并提供来源专属元数据",
            file=sys.stderr,
        )
        return 2
    title = single_line(args.title) or None
    author = single_line(args.author) or None
    published = single_line(args.published) or None
    language = single_line(args.language) or None

    now = datetime.now().astimezone()
    captured_at = now.isoformat(timespec="seconds")
    batch_id = now.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
    batch_dir = root / ".inbox" / "pdf" / batch_id
    try:
        batch_dir.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        print(f"error: 无法创建 PDF 暂存目录: {exc}", file=sys.stderr)
        return 2

    staged: list[dict[str, Any]] = []
    staging_failures: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen_hashes: set[str] = set()
    for source in pdfs:
        try:
            content_hash = sha256_file(source)
        except OSError as exc:
            staging_failures.append(
                {
                    "status": "failed",
                    "bundle": source.name,
                    "error": f"无法读取 PDF: {exc}",
                }
            )
            continue
        if content_hash in seen_hashes:
            warnings.append(f"同一批次内跳过重复 PDF: {source}")
            continue
        seen_hashes.add(content_hash)
        bundle_dir = batch_dir / f"local-pdf-{content_hash[:16]}"
        try:
            bundle, bundle_warnings = build_staged_inputs(
                source,
                bundle_dir=bundle_dir,
                backend=args.backend,
                title_override=title,
                author_override=author,
                published_override=published,
                language_override=language,
                source_type=args.source_type,
                captured_at=captured_at,
            )
        except Exception as exc:
            staging_failures.append(
                {
                    "status": "failed",
                    "bundle": source.name,
                    "error": str(exc),
                }
            )
            continue
        staged.append(bundle)
        warnings.extend(f"{source.name}: {warning}" for warning in bundle_warnings)

    if not staged:
        report = {
            "root": str(root),
            "bundle_root": str(batch_dir),
            "batch_dir": str(batch_dir),
            "imported": 0,
            "skipped": 0,
            "failed": len(staging_failures) or 1,
            "results": staging_failures,
            "warnings": warnings,
        }
        print_import_report(report, args.json)
        return 1
    if staging_failures and not args.json:
        print(
            f"warning: {len(staging_failures)} 个 PDF 在暂存阶段失败",
            file=sys.stderr,
        )

    try:
        from import_source import import_bundles

        report, exit_code = import_bundles(
            root,
            batch_dir,
            move=True,
            pdf_backend=args.backend,
            pdf_reextract=args.reextract,
            pdf_timeout=args.timeout,
            extract_only=args.extract_only,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"error: PDF 导入失败: {exc}", file=sys.stderr)
        return 1

    extraction_failed = sum(
        item.get("extraction_status") == "failed"
        for item in report.get("results", [])
        if isinstance(item, dict)
    )
    report["batch_dir"] = str(batch_dir)
    report["input_count"] = len(pdfs)
    report["staged"] = len(staged)
    report["extraction_failed"] = extraction_failed
    report["warnings"] = warnings
    if extraction_failed:
        exit_code = 1
    if staging_failures:
        report.setdefault("results", []).extend(staging_failures)
        report["failed"] = int(report.get("failed", 0)) + len(staging_failures)
        exit_code = 1
    print_import_report(report, args.json)
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Import local text-layer PDF books or textbooks into an initialized LLM Wiki. "
            "Scanned PDFs are recorded as no_text_layer; OCR is not performed."
        )
    )
    parser.add_argument("pdfs", nargs="*", type=Path, metavar="PDF", help="PDF files or directories")
    parser.add_argument("--root", type=Path, help="Initialized Wiki root")
    parser.add_argument("--backend", choices=BACKENDS, default="auto", help="PDF backend; default: auto")
    parser.add_argument("--title", help="Title override for a single PDF")
    parser.add_argument("--author", help="Author override for a single PDF")
    parser.add_argument("--published", help="Publication date override for a single PDF")
    parser.add_argument("--language", help="Language override applied to the batch")
    parser.add_argument(
        "--source-type",
        choices=SOURCE_TYPES,
        default="book",
        help="Knowledge source type; default: book",
    )
    parser.add_argument("--extract-only", action="store_true", help="Extract without source pages or compile queue")
    parser.add_argument("--reextract", action="store_true", help="Create a new extraction version")
    parser.add_argument(
        "--timeout",
        type=float,
        default=600.0,
        help="External Poppler command timeout in seconds",
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    parser.add_argument("--doctor", action="store_true", help="Check available PDF backends and exit")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be greater than 0")
    if args.doctor:
        report, exit_code = doctor_report()
        print_doctor(report, args.json)
        return exit_code
    return run_import(args)


if __name__ == "__main__":
    raise SystemExit(main())
