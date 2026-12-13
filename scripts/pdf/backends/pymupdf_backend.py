"""PyMuPDF backend: preferred structured text, outline, and table extraction."""

from __future__ import annotations

import contextlib
import io
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Sequence

from ..models import (
    BackendAvailability,
    FlowBlock,
    PDFDocumentModel,
    PDFMetadata,
    PageModel,
    TableData,
)
from ..options import PDFExtractOptions
from .base import (
    BackendRunError,
    BackendUnavailable,
    EncryptedPDFError,
    InvalidPDFError,
    NoTextLayerError,
    caption_type_for,
    chapters_from_entries,
    chapters_from_heading_blocks,
    chapters_from_outline,
    clean_text,
    collapse_whitespace,
    count_text_pages,
    heading_level,
    is_footnote_candidate,
    normalized_repeat_key,
    table_to_markdown,
)


class PyMuPDFBackend:
    """Extract PDF content using PyMuPDF, imported only when invoked."""

    name = "pymupdf"

    @staticmethod
    def _module() -> tuple[Any, str]:
        try:
            import pymupdf as module  # type: ignore[import-not-found]
        except ImportError:
            try:
                import fitz as module  # type: ignore[import-not-found]
            except ImportError as exc:
                raise BackendUnavailable(
                    "PyMuPDF is not installed; install scripts/pdf/requirements.txt",
                    backend="pymupdf",
                ) from exc
        version = clean_text(
            getattr(module, "__version__", None)
            or getattr(module, "VersionBind", None)
            or "unknown"
        )
        return module, version

    def availability(self) -> BackendAvailability:
        try:
            _module, version = self._module()
        except BackendUnavailable as exc:
            return BackendAvailability(
                backend=self.name,
                available=False,
                reason=str(exc),
                capabilities={
                    "text": False,
                    "outline": False,
                    "tables": False,
                    "printed_pages": False,
                },
            )
        return BackendAvailability(
            backend=self.name,
            available=True,
            version=version,
            capabilities={
                "text": True,
                "outline": True,
                "tables": True,
                "printed_pages": True,
            },
        )

    def probe(self, source: Path) -> PDFMetadata:
        module, _version = self._module()
        doc = None
        try:
            doc = module.open(str(source), filetype="pdf")
            if bool(getattr(doc, "needs_pass", False)):
                raise EncryptedPDFError("PDF is encrypted", backend=self.name)
            return _metadata_from_document(doc)
        except (EncryptedPDFError, InvalidPDFError):
            raise
        except Exception as exc:
            raise _map_open_error(exc) from exc
        finally:
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass

    def extract(
        self, source: Path, options: PDFExtractOptions
    ) -> PDFDocumentModel:
        module, version = self._module()
        doc = None
        try:
            doc = module.open(str(source), filetype="pdf")
            if bool(getattr(doc, "needs_pass", False)):
                raise EncryptedPDFError("PDF is encrypted", backend=self.name)
            metadata = _metadata_from_document(doc)
            toc = _read_toc(doc)
            has_page_labels = _has_page_labels(doc)
            outline_titles = [clean_text(item[1]) for item in toc]

            page_details: list[_PageDetails] = []
            for page_index in range(metadata.page_count):
                try:
                    page = doc.load_page(page_index)
                    details = _extract_page(
                        page,
                        page_index=page_index,
                        include_tables=options.include_tables,
                        include_captions=options.include_captions,
                    )
                except Exception as exc:
                    details = _PageDetails(
                        page=PageModel(
                            pdf_page=page_index + 1,
                            status="failed",
                            warnings=[f"page extraction failed: {exc}"],
                        )
                    )
                page_details.append(details)

            body_size = _body_font_size(page_details)
            pages: list[PageModel] = []
            heading_count = 0
            for details in page_details:
                page = details.page
                for block in page.blocks:
                    if block.kind == "paragraph":
                        classification = _classify_block(
                            block,
                            page,
                            body_size=body_size,
                            outline_titles=outline_titles,
                            include_captions=options.include_captions,
                        )
                        block.kind = classification[0]
                        block.level = classification[1]
                        block.caption_type = classification[2]
                        block.confidence = classification[3]
                    if block.kind == "heading":
                        heading_count += 1
                pages.append(page)

            if count_text_pages(pages) == 0:
                raise NoTextLayerError(
                    "PyMuPDF found no text layer", backend=self.name
                )

            outline_chapters = chapters_from_outline(toc, metadata.page_count)
            heading_chapters = chapters_from_heading_blocks(
                pages, metadata.page_count
            )
            if outline_chapters:
                entries = [
                    (chapter.start_page, chapter.level, chapter.title)
                    for chapter in [*outline_chapters, *heading_chapters]
                ]
                chapters = chapters_from_entries(entries, metadata.page_count)
                outline_source = "pdf_toc"
            else:
                chapters = heading_chapters
                outline_source = "heuristic" if chapters else "none"

            cleanup = _running_edge_candidates(pages)
            cleanup["printed_page_labels"] = has_page_labels
            warnings: list[str] = []
            for details in page_details:
                warnings.extend(details.page.warnings)
            if page_details and any(
                details.table_error for details in page_details if details.table_error
            ):
                warnings.append("one or more pages had table extraction errors")
            if not chapters:
                warnings.append("no reliable outline or chapter headings were detected")
            if not has_page_labels:
                warnings.append(
                    "PDF does not define page labels; printed pages are inferred from page text "
                    "or fall back to physical PDF pages"
                )

            structure_status = (
                "structured" if chapters and (toc or heading_count) else "degraded"
            )
            return PDFDocumentModel(
                metadata=metadata,
                backend=self.name,
                backend_version=version,
                structure_status=structure_status,
                outline_source=outline_source,
                pages=pages,
                chapters=chapters,
                warnings=warnings,
                cleanup=cleanup,
            )
        except (
            EncryptedPDFError,
            InvalidPDFError,
            NoTextLayerError,
            BackendRunError,
        ):
            raise
        except Exception as exc:
            mapped = _map_open_error(exc)
            if isinstance(mapped, InvalidPDFError):
                raise mapped from exc
            raise BackendRunError(
                f"PyMuPDF extraction failed: {exc}", backend=self.name
            ) from exc
        finally:
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass


class _PageDetails:
    def __init__(self, *, page: PageModel, table_error: str | None = None) -> None:
        self.page = page
        self.table_error = table_error


def _metadata_from_document(doc: Any) -> PDFMetadata:
    raw = getattr(doc, "metadata", None) or {}
    if not isinstance(raw, dict):
        raw = {}
    try:
        page_count = int(getattr(doc, "page_count", 0) or 0)
    except (TypeError, ValueError):
        page_count = 0
    return PDFMetadata(
        title=clean_text(raw.get("title")) or None,
        author=clean_text(raw.get("author")) or None,
        subject=clean_text(raw.get("subject")) or None,
        keywords=clean_text(raw.get("keywords")) or None,
        creator=clean_text(raw.get("creator")) or None,
        producer=clean_text(raw.get("producer")) or None,
        creation_date=clean_text(raw.get("creationDate")) or None,
        modification_date=clean_text(raw.get("modDate")) or None,
        language=clean_text(raw.get("language")) or None,
        page_count=page_count,
        encrypted=bool(getattr(doc, "is_encrypted", False)),
    )


def _has_page_labels(doc: Any) -> bool:
    try:
        return bool(doc.get_page_labels())
    except Exception:
        return False


def _read_toc(doc: Any) -> list[list[Any]]:
    try:
        toc = doc.get_toc(simple=True)
    except Exception:
        return []
    return [list(item) for item in toc if isinstance(item, (list, tuple))]


def _extract_page(
    page: Any,
    *,
    page_index: int,
    include_tables: bool,
    include_captions: bool,
) -> _PageDetails:
    pdf_page = page_index + 1
    width = float(getattr(page, "rect", None).width) if getattr(page, "rect", None) else 0.0
    height = (
        float(getattr(page, "rect", None).height)
        if getattr(page, "rect", None)
        else 0.0
    )
    try:
        printed_page = clean_text(page.get_label()) or None
    except Exception:
        printed_page = None
    tables: list[TableData] = []
    table_error: str | None = None
    if include_tables:
        try:
            tables = _extract_tables(page, page_index)
        except Exception as exc:
            table_error = str(exc)

    raw_text = ""
    try:
        raw_text = clean_text(page.get_text("text", sort=True))
    except Exception:
        pass

    blocks: list[FlowBlock] = []
    try:
        payload = page.get_text("dict", sort=True) or {}
        raw_blocks = payload.get("blocks", []) if isinstance(payload, dict) else []
        for block_index, raw_block in enumerate(raw_blocks, start=1):
            if not isinstance(raw_block, dict) or raw_block.get("type", 0) != 0:
                continue
            block = _flow_block_from_dict(
                raw_block,
                page_index=page_index,
                block_index=block_index,
                page_width=width,
                page_height=height,
            )
            if block is None:
                continue
            if tables and _overlaps_any_table(block, tables):
                continue
            blocks.append(block)
    except Exception as exc:
        raw_text = raw_text or ""
        table_error = table_error or f"text block extraction failed: {exc}"

    if not raw_text:
        raw_text = "\n".join(block.text for block in blocks).strip()
    status = "text" if raw_text.strip() else "no_text_layer"
    page_warnings: list[str] = []
    if table_error:
        page_warnings.append(f"table extraction failed: {table_error}")

    return _PageDetails(
        page=PageModel(
            pdf_page=pdf_page,
            printed_page=printed_page,
            width=width,
            height=height,
            status=status,
            text=raw_text,
            blocks=blocks,
            tables=tables,
            warnings=page_warnings,
        ),
        table_error=table_error,
    )


def _flow_block_from_dict(
    raw_block: dict[str, Any],
    *,
    page_index: int,
    block_index: int,
    page_width: float,
    page_height: float,
) -> FlowBlock | None:
    lines = raw_block.get("lines", [])
    if not isinstance(lines, list):
        return None
    line_texts: list[str] = []
    sizes: list[tuple[float, int]] = []
    bold_chars = 0
    total_chars = 0
    for line in lines:
        if not isinstance(line, dict):
            continue
        spans = line.get("spans", [])
        if not isinstance(spans, list):
            continue
        span_texts: list[str] = []
        for span in spans:
            if not isinstance(span, dict):
                continue
            text = clean_text(span.get("text"))
            if not text:
                continue
            span_texts.append(text)
            char_count = max(1, len(text))
            try:
                size = float(span.get("size", 0.0))
            except (TypeError, ValueError):
                size = 0.0
            sizes.append((size, char_count))
            total_chars += char_count
            flags = int(span.get("flags", 0) or 0)
            font = clean_text(span.get("font")).casefold()
            if flags & 16 or "bold" in font or "black" in font or "heavy" in font:
                bold_chars += char_count
        text = "".join(span_texts).strip()
        if text:
            line_texts.append(text)
    text = "\n".join(line_texts).strip()
    if not text:
        return None
    text = clean_text(text)
    if not text:
        return None
    weighted_size = (
        sum(size * count for size, count in sizes) / max(1, sum(c for _, c in sizes))
        if sizes
        else 0.0
    )
    bbox_raw = raw_block.get("bbox")
    bbox = _bbox_tuple(bbox_raw)
    bold = bool(total_chars and bold_chars / total_chars >= 0.6)
    block = FlowBlock(
        id=f"p{page_index + 1:04d}-b{block_index:03d}",
        kind="paragraph",
        page_index=page_index,
        text=text,
        bbox=bbox,
        style={
            "font_size": round(weighted_size, 3),
            "bold": bold,
            "line_count": len(line_texts),
            "page_width": page_width,
            "page_height": page_height,
        },
    )
    detected_caption = caption_type_for(text)
    if detected_caption:
        block.kind = "caption"
        block.caption_type = detected_caption
        block.confidence = "high"
    return block


def _extract_tables(page: Any, page_index: int) -> list[TableData]:
    # Some PyMuPDF versions print an informational banner from find_tables().
    # Keep machine-readable CLI output uncontaminated.
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        finder = page.find_tables()
    raw_tables: Iterable[Any]
    if finder is None:
        return []
    raw_tables = getattr(finder, "tables", finder)
    result: list[TableData] = []
    for ordinal, table in enumerate(raw_tables or [], start=1):
        try:
            rows_raw = table.extract()
        except Exception:
            rows_raw = []
        rows = [
            [clean_text(cell) for cell in row]
            for row in (rows_raw or [])
            if isinstance(row, (list, tuple))
        ]
        markdown = table_to_markdown(rows)
        status = "extracted" if rows and markdown else "partial"
        result.append(
            TableData(
                id=f"p{page_index + 1:04d}-t{ordinal:02d}",
                page_index=page_index,
                rows=rows,
                markdown=markdown,
                bbox=_bbox_tuple(getattr(table, "bbox", None)),
                status=status,
                warnings=[] if status == "extracted" else ["no usable table cells"],
            )
        )
    return result


def _bbox_tuple(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        return tuple(float(part) for part in value)  # type: ignore[return-value]
    except (TypeError, ValueError):
        return None


def _overlaps_any_table(block: FlowBlock, tables: Sequence[TableData]) -> bool:
    if block.bbox is None:
        return False
    for table in tables:
        if table.bbox and _overlap_ratio(block.bbox, table.bbox) >= 0.55:
            return True
    return False


def _overlap_ratio(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> float:
    x0 = max(first[0], second[0])
    y0 = max(first[1], second[1])
    x1 = min(first[2], second[2])
    y1 = min(first[3], second[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    intersection = (x1 - x0) * (y1 - y0)
    area = max(1e-9, (first[2] - first[0]) * (first[3] - first[1]))
    return intersection / area


def _body_font_size(details: Sequence[_PageDetails]) -> float:
    weighted = Counter()
    total = 0
    for detail in details:
        for block in detail.page.blocks:
            size = float(block.style.get("font_size", 0.0) or 0.0)
            count = len(block.text)
            if size > 0 and count > 0:
                weighted[round(size, 2)] += count
                total += count
    if not weighted or total == 0:
        return 0.0
    # Trim likely tiny footnotes and display-title outliers by using the mode.
    return float(weighted.most_common(1)[0][0])


def _classify_block(
    block: FlowBlock,
    page: PageModel,
    *,
    body_size: float,
    outline_titles: Sequence[str],
    include_captions: bool,
) -> tuple[str, int | None, str | None, str | None]:
    text = collapse_whitespace(block.text)
    if include_captions:
        caption_type = caption_type_for(text)
        if caption_type:
            return "caption", None, caption_type, "high"
    level = heading_level(
        text,
        font_size=float(block.style.get("font_size", 0.0) or 0.0),
        body_size=body_size,
        bold=bool(block.style.get("bold", False)),
        line_count=int(block.style.get("line_count", 1) or 1),
        outline_titles=outline_titles,
    )
    if level is not None:
        return "heading", level, None, "high" if level <= 2 else "medium"
    font_size = float(block.style.get("font_size", 0.0) or 0.0)
    bottom_ratio = 0.0
    if block.bbox and page.height > 0:
        bottom_ratio = block.bbox[3] / page.height
    if bottom_ratio >= 0.72 and font_size and body_size and font_size < body_size * 0.92:
        if is_footnote_candidate(text):
            return "footnote", None, None, "medium"
    return "paragraph", None, None, None


def _running_edge_candidates(pages: Sequence[PageModel]) -> dict[str, list[str]]:
    if len(pages) < 3:
        return {"running_headers": [], "running_footers": []}
    collected: dict[str, defaultdict[str, set[int]]] = {
        "header": defaultdict(set),
        "footer": defaultdict(set),
    }
    samples: dict[str, dict[str, str]] = {"header": {}, "footer": {}}
    for page in pages:
        if page.height <= 0:
            continue
        for block in page.blocks:
            if block.bbox is None or len(block.text) > 200:
                continue
            y0 = block.bbox[1] / page.height
            y1 = block.bbox[3] / page.height
            edge = "header" if y1 <= 0.12 else "footer" if y0 >= 0.88 else None
            if edge is None:
                continue
            key = normalized_repeat_key(block.text)
            if not key:
                continue
            collected[edge][key].add(page.pdf_page)
            samples[edge].setdefault(key, collapse_whitespace(block.text))
    threshold = max(3, math.ceil(len(pages) * 0.2))
    result: dict[str, list[str]] = {
        "running_headers": [],
        "running_footers": [],
    }
    for edge, output_key in (
        ("header", "running_headers"),
        ("footer", "running_footers"),
    ):
        result[output_key] = [
            samples[edge][key]
            for key, page_numbers in collected[edge].items()
            if len(page_numbers) >= threshold
        ]
    return result


def _map_open_error(exc: Exception) -> Exception:
    text = str(exc).casefold()
    if "encrypted" in text or "password" in text:
        return EncryptedPDFError(str(exc), backend="pymupdf")
    if any(
        marker in text
        for marker in (
            "cannot open",
            "failed to open",
            "not a pdf",
            "no file",
            "format error",
            "syntax error",
        )
    ):
        return InvalidPDFError(str(exc), backend="pymupdf")
    return BackendRunError(f"PyMuPDF could not read the PDF: {exc}", backend="pymupdf")
