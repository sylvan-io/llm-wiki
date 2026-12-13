"""Pure-Python pypdf fallback backend for text-only extraction."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..models import (
    BackendAvailability,
    FlowBlock,
    PDFDocumentModel,
    PDFMetadata,
    PageModel,
)
from ..options import PDFExtractOptions
from .base import (
    BackendRunError,
    BackendUnavailable,
    EncryptedPDFError,
    InvalidPDFError,
    NoTextLayerError,
    caption_type_for,
    chapters_from_heading_blocks,
    clean_text,
    collapse_whitespace,
    count_text_pages,
    heading_level,
)


class PyPDFBackend:
    """Extract page text with pypdf without promising layout or tables."""

    name = "pypdf"

    @staticmethod
    def _module() -> tuple[Any, str]:
        try:
            import pypdf  # type: ignore[import-not-found]
        except ImportError as exc:
            raise BackendUnavailable(
                "pypdf is not installed; install scripts/pdf/requirements.txt",
                backend="pypdf",
            ) from exc
        return pypdf, clean_text(getattr(pypdf, "__version__", "unknown")) or "unknown"

    def availability(self) -> BackendAvailability:
        try:
            _pypdf, version = self._module()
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
                "outline": False,
                "tables": False,
                "printed_pages": False,
            },
        )

    def probe(self, source: Path) -> PDFMetadata:
        pypdf, _version = self._module()
        try:
            reader = pypdf.PdfReader(str(source), strict=False)
            if bool(getattr(reader, "is_encrypted", False)):
                raise EncryptedPDFError("PDF is encrypted", backend=self.name)
            return _metadata_from_reader(reader)
        except (EncryptedPDFError, InvalidPDFError):
            raise
        except Exception as exc:
            raise _map_error(exc) from exc

    def extract(
        self, source: Path, options: PDFExtractOptions
    ) -> PDFDocumentModel:
        pypdf, version = self._module()
        try:
            reader = pypdf.PdfReader(str(source), strict=False)
            if bool(getattr(reader, "is_encrypted", False)):
                raise EncryptedPDFError("PDF is encrypted", backend=self.name)
        except (EncryptedPDFError, InvalidPDFError):
            raise
        except Exception as exc:
            raise _map_error(exc) from exc

        metadata = _metadata_from_reader(reader)
        page_labels = _page_labels(reader)
        pages: list[PageModel] = []
        used_physical_fallback = False
        for page_index in range(metadata.page_count):
            page_warnings: list[str] = []
            try:
                raw_text = clean_text(reader.pages[page_index].extract_text())
            except Exception as exc:
                raw_text = ""
                page_warnings.append(f"page text extraction failed: {exc}")
            printed_page = page_labels.get(page_index)
            if not printed_page:
                used_physical_fallback = True
            blocks = _blocks_from_text(
                raw_text,
                page_index=page_index,
                include_captions=options.include_captions,
            )
            page_status = "text" if raw_text.strip() else "no_text_layer"
            pages.append(
                PageModel(
                    pdf_page=page_index + 1,
                    printed_page=printed_page,
                    status=page_status,
                    text=raw_text,
                    blocks=blocks,
                    warnings=page_warnings,
                )
            )

        if count_text_pages(pages) == 0:
            raise NoTextLayerError("pypdf found no text layer", backend=self.name)

        chapters = chapters_from_heading_blocks(pages, metadata.page_count)
        warnings = ["pypdf provides text-only extraction with limited layout"]
        if not chapters:
            warnings.append("no reliable chapter headings were detected")
        if used_physical_fallback:
            warnings.append(
                "printed page labels were unavailable; use physical PDF page numbers"
            )
        return PDFDocumentModel(
            metadata=metadata,
            backend=self.name,
            backend_version=version,
            structure_status="text_only",
            outline_source="heuristic" if chapters else "none",
            pages=pages,
            chapters=chapters,
            warnings=warnings,
            cleanup={
                "running_headers": [],
                "running_footers": [],
                "printed_page_labels": bool(page_labels),
            },
        )


def _metadata_from_reader(reader: Any) -> PDFMetadata:
    raw = getattr(reader, "metadata", None) or {}
    try:
        page_count = len(reader.pages)
    except Exception:
        page_count = 0
    return PDFMetadata(
        title=_mapping_value(raw, "/Title"),
        author=_mapping_value(raw, "/Author"),
        subject=_mapping_value(raw, "/Subject"),
        keywords=_mapping_value(raw, "/Keywords"),
        creator=_mapping_value(raw, "/Creator"),
        producer=_mapping_value(raw, "/Producer"),
        creation_date=_mapping_value(raw, "/CreationDate"),
        modification_date=_mapping_value(raw, "/ModDate"),
        language=_mapping_value(raw, "/Lang"),
        page_count=page_count,
        encrypted=bool(getattr(reader, "is_encrypted", False)),
    )


def _mapping_value(mapping: Any, key: str) -> str | None:
    try:
        value = mapping.get(key)
    except Exception:
        return None
    text = clean_text(value)
    return text or None


def _page_labels(reader: Any) -> dict[int, str]:
    try:
        labels = list(reader.page_labels)
    except Exception:
        return {}
    return {
        index: clean_text(label)
        for index, label in enumerate(labels)
        if clean_text(label)
    }


def _blocks_from_text(
    text: str, *, page_index: int, include_captions: bool
) -> list[FlowBlock]:
    blocks: list[FlowBlock] = []
    paragraph_lines: list[str] = []
    block_counter = 0

    def flush() -> None:
        nonlocal block_counter
        value = "\n".join(paragraph_lines).strip()
        paragraph_lines.clear()
        if not value:
            return
        block_counter += 1
        blocks.append(
            FlowBlock(
                id=f"p{page_index + 1:04d}-b{block_counter:03d}",
                kind="paragraph",
                page_index=page_index,
                text=value,
                style={"line_count": value.count("\n") + 1},
            )
        )

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            flush()
            continue
        caption_type = caption_type_for(line) if include_captions else None
        level = heading_level(line)
        if caption_type or level is not None:
            flush()
            block_counter += 1
            blocks.append(
                FlowBlock(
                    id=f"p{page_index + 1:04d}-b{block_counter:03d}",
                    kind="caption" if caption_type else "heading",
                    page_index=page_index,
                    text=collapse_whitespace(line),
                    level=level if not caption_type else None,
                    caption_type=caption_type,
                    confidence="high" if level == 1 else "medium" if level else None,
                )
            )
        else:
            paragraph_lines.append(line)
    flush()
    return blocks


def _map_error(exc: Exception) -> Exception:
    name = type(exc).__name__.casefold()
    text = str(exc).casefold()
    if "encrypted" in name or "encrypted" in text or "password" in text:
        return EncryptedPDFError(str(exc), backend="pypdf")
    if any(
        marker in name or marker in text
        for marker in (
            "pdffilereaderror",
            "invalidpdf",
            "not a pdf",
            "eof marker",
            "xref",
        )
    ):
        return InvalidPDFError(str(exc), backend="pypdf")
    return BackendRunError(f"pypdf extraction failed: {exc}", backend="pypdf")
