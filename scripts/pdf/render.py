"""Render a backend-neutral PDF document model into deterministic files."""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

from .models import FlowBlock, PDFDocumentModel, PageModel, TableData
from .options import PDFExtractOptions


_SAFE_NAME_RE = re.compile(r"[^\w\u3400-\u9fff.-]+", re.UNICODE)
_MULTI_DASH_RE = re.compile(r"[-_.]{2,}")
_COMMENT_UNSAFE_RE = re.compile(r"--+")
_LINEBREAK_RE = re.compile(r"[\r\n]+")


@dataclass
class RenderResult:
    """Paths and conservative-cleanup counts from one rendered extraction."""

    content_path: str
    structure_path: str
    pages: list[str] = field(default_factory=list)
    chapters: list[str] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    removed_running_headers: int = 0
    removed_running_footers: int = 0

    @property
    def page_paths(self) -> list[str]:
        return self.pages

    @property
    def chapter_paths(self) -> list[str]:
        return self.chapters

    @property
    def table_paths(self) -> list[str]:
        return self.tables

    def to_dict(self) -> dict[str, Any]:
        return {
            "content_path": self.content_path,
            "structure_path": self.structure_path,
            "pages": self.pages,
            "chapters": self.chapters,
            "tables": self.tables,
            "warnings": self.warnings,
            "removed_running_headers": self.removed_running_headers,
            "removed_running_footers": self.removed_running_footers,
        }


def render_document(
    document: PDFDocumentModel,
    output_dir: Path,
    *,
    source_path: Path,
    source_sha256: str,
    options: PDFExtractOptions | None = None,
    generated_at: str | None = None,
) -> RenderResult:
    """Write content, structure, pages, chapters, and tables.

    Header/footer cleanup is applied only to ``content.md`` and chapter files.
    ``pages/NNNN.txt`` always receives the backend's unmodified page text.
    """

    options = options or PDFExtractOptions()
    output_dir = output_dir.resolve(strict=False)
    output_dir.mkdir(parents=True, exist_ok=True)
    pages_dir = output_dir / "pages"
    chapters_dir = output_dir / "chapters"
    tables_dir = output_dir / "tables"
    pages_dir.mkdir(parents=True, exist_ok=True)
    chapters_dir.mkdir(parents=True, exist_ok=True)
    tables_dir.mkdir(parents=True, exist_ok=True)

    generated = generated_at or datetime.now().astimezone().isoformat(
        timespec="seconds"
    )
    pages_by_number = {page.pdf_page: page for page in document.pages}
    cleanup = _cleanup_sets(document) if options.cleanup else (set(), set())
    header_keys, footer_keys = cleanup
    removed = {"header": 0, "footer": 0}
    render_warnings: list[str] = []

    content_header = _content_header(
        document,
        source_path=source_path,
        source_sha256=source_sha256,
        generated_at=generated,
    )
    content_parts = [content_header]
    title = _display_title(document)
    content_parts.append(f"# {_inline_text(title)}")
    content_parts.append(
        _render_pages(
            document,
            range(1, document.page_count + 1),
            header_keys=header_keys,
            footer_keys=footer_keys,
            removed=removed,
            track_removed=True,
        )
    )
    content = "\n\n".join(part for part in content_parts if part).rstrip() + "\n"
    content_path = output_dir / "content.md"
    _write_text_atomic(content_path, content)

    page_paths: list[str] = []
    for page in document.pages:
        page_text = _raw_page_text(page)
        path = pages_dir / f"{page.pdf_page:04d}.txt"
        _write_text_atomic(path, page_text.rstrip("\n") + "\n")
        page_paths.append(path.relative_to(output_dir).as_posix())

    chapter_paths: list[str] = []
    seen_names: dict[str, int] = {}
    for index, (chapter_title, start_page, end_page) in enumerate(
        _chapter_ranges(document), start=1
    ):
        if start_page not in pages_by_number and document.page_count:
            start_page = min(max(1, start_page), document.page_count)
        safe_title = _safe_filename(chapter_title, fallback=f"chapter-{index:04d}")
        duplicate_index = seen_names.get(safe_title, 0) + 1
        seen_names[safe_title] = duplicate_index
        suffix = f"-{duplicate_index}" if duplicate_index > 1 else ""
        path = chapters_dir / f"{index:04d}-{safe_title}{suffix}.md"
        chapter_parts = [
            "<!--",
            f"pdf-source: {_comment_value(str(source_path))}",
            f"pdf-sha256: {source_sha256}",
            f"chapter: {_comment_value(chapter_title)}",
            f"pdf-pages: {start_page}-{end_page}",
            f"extraction-backend: {_comment_value(document.backend)} "
            f"{_comment_value(document.backend_version)}",
            f"generated-at: {_comment_value(generated)}",
            "-->",
            f"# {_inline_text(chapter_title)}",
        ]
        chapter_parts.append(
            _render_pages(
                document,
                range(start_page, end_page + 1),
                header_keys=header_keys,
                footer_keys=footer_keys,
                removed=removed,
                track_removed=False,
            )
        )
        chapter_text = (
            "\n\n".join(part for part in chapter_parts if part).rstrip() + "\n"
        )
        _write_text_atomic(path, chapter_text)
        chapter_paths.append(path.relative_to(output_dir).as_posix())

    table_paths: list[str] = []
    for page in document.pages:
        for ordinal, table in enumerate(page.tables, start=1):
            path = tables_dir / f"p{page.pdf_page:04d}-t{ordinal:02d}.md"
            table_text = _render_table_file(
                table,
                page=page,
                generated_at=generated,
            )
            _write_text_atomic(path, table_text)
            table_paths.append(path.relative_to(output_dir).as_posix())

    structure_payload = {
        "schema_version": 1,
        "source_path": str(source_path),
        "source_sha256": source_sha256,
        "generated_at": generated,
        "document": document.to_dict(),
    }
    structure_path = output_dir / "structure.json"
    _write_json_atomic(structure_path, structure_payload)

    if removed["header"] or removed["footer"]:
        render_warnings.append(
            "conservatively removed repeated running text from content/chapters: "
            f"headers={removed['header']}, footers={removed['footer']}"
        )
    if not chapter_paths:
        # Defensive fallback; _chapter_ranges normally always returns one range.
        fallback = chapters_dir / "0001-full-book.md"
        _write_text_atomic(fallback, content)
        chapter_paths.append(fallback.relative_to(output_dir).as_posix())

    return RenderResult(
        content_path=content_path.relative_to(output_dir).as_posix(),
        structure_path=structure_path.relative_to(output_dir).as_posix(),
        pages=page_paths,
        chapters=chapter_paths,
        tables=table_paths,
        warnings=render_warnings,
        removed_running_headers=removed["header"],
        removed_running_footers=removed["footer"],
    )


def _content_header(
    document: PDFDocumentModel,
    *,
    source_path: Path,
    source_sha256: str,
    generated_at: str,
) -> str:
    warning_text = "; ".join(
        collapse for collapse in (_inline_comment_warning(item) for item in document.warnings)
        if collapse
    )
    if not warning_text:
        warning_text = "none"
    return "\n".join(
        [
            "<!--",
            f"pdf-source: {_comment_value(str(source_path))}",
            f"pdf-sha256: {source_sha256}",
            f"pdf-title: {_comment_value(_display_title(document))}",
            f"extraction-backend: {_comment_value(document.backend)} "
            f"{_comment_value(document.backend_version)}",
            f"structure-status: {_comment_value(document.structure_status)}",
            f"outline-source: {_comment_value(document.outline_source)}",
            f"extracted-at: {_comment_value(generated_at)}",
            "citation-format: p. <printed-page> (PDF p. <physical-page>); "
            "use PDF p. N when no printed page exists",
            f"warnings: {_comment_value(warning_text)}",
            "-->",
        ]
    )


def _render_pages(
    document: PDFDocumentModel,
    page_numbers: Iterable[int],
    *,
    header_keys: set[str],
    footer_keys: set[str],
    removed: dict[str, int],
    track_removed: bool,
) -> str:
    parts: list[str] = []
    pages_by_number = {page.pdf_page: page for page in document.pages}
    for page_number in page_numbers:
        page = pages_by_number.get(page_number)
        if page is None:
            continue
        parts.append(_page_marker(page))
        rendered = _render_page_content(
            page,
            header_keys=header_keys,
            footer_keys=footer_keys,
            removed=removed,
            track_removed=track_removed,
        )
        if rendered:
            parts.append(rendered)
        elif page.status != "text":
            parts.append("> 本页未检测到可提取文本层。")
    return "\n\n".join(parts).strip()


def _render_page_content(
    page: PageModel,
    *,
    header_keys: set[str],
    footer_keys: set[str],
    removed: dict[str, int],
    track_removed: bool,
) -> str:
    items: list[tuple[float, int, str, Any]] = []
    for block in page.blocks:
        y = block.bbox[1] if block.bbox else float("inf")
        items.append((y, 0, block.id, block))
    for table in page.tables:
        y = table.bbox[1] if table.bbox else float("inf")
        items.append((y, 1, table.id, table))
    items.sort(key=lambda item: (item[0], item[1], item[2]))

    parts: list[str] = []
    for _y, kind_order, _item_id, item in items:
        if kind_order == 1:
            table = item
            parts.append(_render_table_inline(table))
            continue
        block = item
        if _should_drop_running_block(
            block,
            page,
            header_keys=header_keys,
            footer_keys=footer_keys,
            removed=removed,
            track_removed=track_removed,
        ):
            continue
        rendered = _render_flow_block(block)
        if rendered:
            parts.append(rendered)
    return "\n\n".join(parts).strip()


def _render_flow_block(block: FlowBlock) -> str:
    text = block.text.strip()
    if not text:
        return ""
    if block.kind == "heading":
        level = max(1, min(6, block.level or 1))
        return f"{'#' * level} {_inline_text(text)}"
    if block.kind == "caption":
        kind = block.caption_type or "caption"
        return f"<!-- caption: {kind} -->\n\n*{_inline_text(text)}*"
    if block.kind == "footnote":
        return "\n".join(f"> {line}" for line in text.splitlines())
    return text


def _render_table_inline(table: TableData) -> str:
    markdown = table.markdown.strip() or _table_markdown_from_rows(table.rows)
    header = f"<!-- table: {table.id}; status: {table.status} -->"
    if not markdown:
        return f"{header}\n\n> 表格结构未能可靠提取。"
    return f"{header}\n\n{markdown}"


def _render_table_file(
    table: TableData,
    *,
    page: PageModel,
    generated_at: str,
) -> str:
    markdown = table.markdown.strip() or _table_markdown_from_rows(table.rows)
    lines = [
        "<!--",
        f"table-id: {table.id}",
        f"pdf-page: {page.pdf_page}",
        f"printed-page: {page.printed_page or 'unknown'}",
        f"status: {table.status}",
        f"generated-at: {_comment_value(generated_at)}",
        "-->",
        f"# {table.id}",
    ]
    if table.warnings:
        lines.append("## 警告")
        lines.extend(f"- {warning}" for warning in table.warnings)
    lines.append(markdown or "> 表格结构未能可靠提取。")
    return "\n\n".join(lines).rstrip() + "\n"


def _table_markdown_from_rows(rows: Sequence[Sequence[str]]) -> str:
    cleaned: list[list[str]] = []
    for row in rows:
        cleaned.append([str(cell).replace("|", "\\|").replace("\n", "<br>") for cell in row])
    if not cleaned:
        return ""
    width = max(len(row) for row in cleaned)
    for row in cleaned:
        row.extend([""] * (width - len(row)))
    header = cleaned[0]
    body = cleaned[1:]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in range(width)) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in body)
    return "\n".join(lines)


def _chapter_ranges(
    document: PDFDocumentModel,
) -> list[tuple[str, int, int]]:
    if document.page_count <= 0:
        return [(_display_title(document), 1, 1)]
    chapters = [chapter for chapter in document.chapters if chapter.start_page >= 1]
    if not chapters:
        return [(_display_title(document), 1, document.page_count)]

    top_level = min(chapter.level for chapter in chapters)
    top = sorted(
        [chapter for chapter in chapters if chapter.level == top_level],
        key=lambda chapter: (chapter.start_page, chapter.title.casefold()),
    )
    if not top:
        return [(_display_title(document), 1, document.page_count)]

    ranges: list[tuple[str, int, int]] = []
    first_start = min(document.page_count, max(1, top[0].start_page))
    if first_start > 1:
        ranges.append(("前置内容", 1, first_start - 1))
    for index, chapter in enumerate(top):
        start = min(document.page_count, max(1, chapter.start_page))
        if index + 1 < len(top):
            next_start = min(document.page_count, max(start, top[index + 1].start_page))
            end = max(start, next_start - 1)
        else:
            end = min(document.page_count, max(start, chapter.end_page))
        ranges.append((chapter.title, start, end))
    if not ranges:
        return [(_display_title(document), 1, document.page_count)]
    return ranges


def _cleanup_sets(document: PDFDocumentModel) -> tuple[set[str], set[str]]:
    headers = {
        _repeat_key(value)
        for value in document.cleanup.get("running_headers", [])
        if _repeat_key(value)
    }
    footers = {
        _repeat_key(value)
        for value in document.cleanup.get("running_footers", [])
        if _repeat_key(value)
    }
    detected = _detect_repeated_edges(document.pages)
    headers.update(detected[0])
    footers.update(detected[1])
    return headers, footers


def _detect_repeated_edges(pages: Sequence[PageModel]) -> tuple[set[str], set[str]]:
    if len(pages) < 3:
        return set(), set()
    from collections import defaultdict

    found: dict[str, defaultdict[str, set[int]]] = {
        "header": defaultdict(set),
        "footer": defaultdict(set),
    }
    for page in pages:
        if page.height <= 0:
            continue
        for block in page.blocks:
            if len(block.text) > 200:
                continue
            edge: str | None = None
            if block.bbox is not None:
                y0 = block.bbox[1] / page.height
                y1 = block.bbox[3] / page.height
                edge = "header" if y1 <= 0.12 else "footer" if y0 >= 0.88 else None
            style_edge = block.style.get("edge")
            if style_edge in {"header", "footer"}:
                edge = str(style_edge)
            if not edge:
                continue
            key = _repeat_key(block.text)
            if key:
                found[edge][key].add(page.pdf_page)
    threshold = max(3, math.ceil(len(pages) * 0.2))
    return (
        {key for key, page_ids in found["header"].items() if len(page_ids) >= threshold},
        {key for key, page_ids in found["footer"].items() if len(page_ids) >= threshold},
    )


def _should_drop_running_block(
    block: FlowBlock,
    page: PageModel,
    *,
    header_keys: set[str],
    footer_keys: set[str],
    removed: dict[str, int],
    track_removed: bool,
) -> bool:
    if block.kind == "heading":
        return False
    key = _repeat_key(block.text)
    if not key:
        return False
    bbox = block.bbox
    edge: str | None = None
    if bbox and page.height > 0:
        if bbox[3] / page.height <= 0.12:
            edge = "header"
        elif bbox[1] / page.height >= 0.88:
            edge = "footer"
    style_edge = block.style.get("edge")
    if style_edge in {"header", "footer"}:
        edge = str(style_edge)
    if edge == "header" and key in header_keys:
        if track_removed:
            removed["header"] += 1
        return True
    if edge == "footer" and key in footer_keys:
        if track_removed:
            removed["footer"] += 1
        return True
    return False


def _raw_page_text(page: PageModel) -> str:
    if page.text.strip():
        return page.text
    return "\n".join(block.text for block in page.blocks if block.text.strip())


def _page_marker(page: PageModel) -> str:
    if page.printed_page:
        return f"<!-- pdf-page: {page.pdf_page}; printed-page: {page.printed_page} -->"
    return f"<!-- pdf-page: {page.pdf_page} -->"


def _display_title(document: PDFDocumentModel) -> str:
    title = _inline_text(document.metadata.title or "")
    return title or "PDF 文档"


def _inline_text(value: str) -> str:
    return " ".join(str(value or "").split())


def _repeat_key(value: str) -> str:
    lowered = " ".join(str(value or "").casefold().split())
    return re.sub(r"\d+", "#", lowered).strip(" -_|")


def _comment_value(value: str) -> str:
    text = _LINEBREAK_RE.sub(" ", str(value or "")).strip()
    return _COMMENT_UNSAFE_RE.sub("- -", text)


def _inline_comment_warning(value: str) -> str:
    return _inline_text(_comment_value(value))


def _safe_filename(value: str, *, fallback: str, max_length: int = 96) -> str:
    text = _SAFE_NAME_RE.sub("-", _LINEBREAK_RE.sub(" ", value)).strip("-._ ")
    text = _MULTI_DASH_RE.sub("-", text)
    text = text[:max_length].rstrip("-._ ")
    return text or fallback


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}-", suffix=".tmp", dir=str(path.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _write_text_atomic(path, text)
