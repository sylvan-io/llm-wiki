"""Backend protocol, exceptions, and dependency-free extraction helpers."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any, Iterable, Protocol, Sequence, runtime_checkable

from ..models import (
    BackendAvailability,
    Chapter,
    FlowBlock,
    PDFDocumentModel,
    PDFMetadata,
)
from ..options import PDFExtractOptions


class PDFBackendError(Exception):
    """Base exception for PDF backend failures."""

    def __init__(self, message: str, *, backend: str | None = None) -> None:
        super().__init__(message)
        self.backend = backend


class BackendUnavailable(PDFBackendError):
    """The backend runtime or executable is unavailable."""


class BackendRunError(PDFBackendError):
    """The backend was available but failed to complete extraction."""


class EncryptedPDFError(PDFBackendError):
    """The PDF requires a password before it can be read."""


class InvalidPDFError(PDFBackendError):
    """The input is not a readable PDF document."""


class NoTextLayerError(PDFBackendError):
    """No extractable text layer was found in the document."""


@runtime_checkable
class PDFBackend(Protocol):
    """Interface implemented by all PDF extraction backends."""

    name: str

    def availability(self) -> BackendAvailability:
        """Return executable/module availability without opening a document."""

    def probe(self, source: Path) -> PDFMetadata:
        """Read metadata without rendering derived files."""

    def extract(
        self, source: Path, options: PDFExtractOptions
    ) -> PDFDocumentModel:
        """Extract one PDF into the backend-neutral document model."""


_CHAPTER_RE = re.compile(
    r"^\s*(?:"
    r"第\s*[0-9一二三四五六七八九十百千零〇两]+\s*[章节篇部卷]"
    r"|chapter\s+[0-9ivxlcdm]+"
    r"|part\s+[0-9ivxlcdm]+"
    r")(?=\s|$|[.:：、\-—]|[\u4e00-\u9fff])",
    re.IGNORECASE,
)
_SECTION_RE = re.compile(
    r"^\s*(\d{1,2}(?:\.\d{1,2}){0,4})\.?(?:\s+|$)\S+"
)
_APPENDIX_RE = re.compile(
    r"^\s*(?:附录|appendix)\s*[A-Z0-9一二三四五六七八九十]*",
    re.IGNORECASE,
)
_CAPTION_RE = re.compile(
    r"^\s*(?:"
    r"图\s*[0-9一二三四五六七八九十]+(?:[.．-]\d+)*"
    r"|表\s*[0-9一二三四五六七八九十]+(?:[.．-]\d+)*"
    r"|figure\s+[0-9]+(?:[.-]\d+)*"
    r"|table\s+[0-9]+(?:[.-]\d+)*"
    r"|fig\.\s*[0-9]+"
    r")(?=\s|$|[.:：、\-—]|[\u4e00-\u9fff])",
    re.IGNORECASE,
)
_FOOTNOTE_RE = re.compile(r"^\s*(?:\[\d+\]|[¹²³⁴⁵⁶⁷⁸⁹⁰]+|\d{1,3})\s+\S")
_PAGE_NUMBER_RE = re.compile(r"^(?:\d{1,5}|[ivxlcdm]{1,10})$", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")
_SENTENCE_ENDINGS = tuple("。！？.!?：:；;")


def clean_text(value: Any) -> str:
    """Normalize a scalar extracted from metadata or a PDF text span."""

    if value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return str(value).replace("\x00", "").strip()


def collapse_whitespace(value: str) -> str:
    return _WHITESPACE_RE.sub(" ", value).strip()


def normalized_repeat_key(value: str) -> str:
    """Normalize running headers/footers while retaining their visible words."""

    text = collapse_whitespace(value).casefold()
    text = re.sub(r"\d+", "#", text)
    return text.strip(" -_|")


def heading_level(
    text: str,
    *,
    font_size: float | None = None,
    body_size: float | None = None,
    bold: bool = False,
    line_count: int = 1,
    outline_titles: Iterable[str] = (),
) -> int | None:
    """Conservatively infer a heading level for one text block."""

    value = collapse_whitespace(text)
    if not value or len(value) > 180 or line_count > 3:
        return None

    normalized_outline = {
        collapse_whitespace(title).casefold(): True
        for title in outline_titles
        if collapse_whitespace(title)
    }
    if value.casefold() in normalized_outline:
        match = _SECTION_RE.match(value)
        return min(6, max(1, match.group(1).count(".") + 1)) if match else 1

    if _CHAPTER_RE.match(value) or _APPENDIX_RE.match(value):
        return 1

    match = _SECTION_RE.match(value)
    if match and not value.endswith(_SENTENCE_ENDINGS):
        return min(6, max(1, match.group(1).count(".") + 1))

    if font_size and body_size and body_size > 0:
        ratio = font_size / body_size
        if ratio >= 1.12 and (bold or ratio >= 1.25):
            if font_size >= body_size * 1.45 and line_count <= 2:
                return 1
            if font_size >= body_size * 1.25 and line_count <= 2:
                return 2
            return 3
    return None


def caption_type_for(text: str) -> str | None:
    """Return ``figure``/``table`` for a likely caption, otherwise ``None``."""

    value = collapse_whitespace(text)
    if not value or len(value) > 500:
        return None
    match = _CAPTION_RE.match(value)
    if not match:
        return None
    prefix = match.group(0).casefold()
    if prefix.startswith(("图", "figure", "fig.")):
        return "figure"
    return "table"


def is_footnote_candidate(text: str) -> bool:
    value = collapse_whitespace(text)
    return bool(value) and len(value) <= 300 and bool(_FOOTNOTE_RE.match(value))


def infer_printed_page(text: str) -> str | None:
    """Infer a printed page label only from a short edge line."""

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    for candidate in (lines[:3] + lines[-3:]):
        compact = collapse_whitespace(candidate)
        if _PAGE_NUMBER_RE.fullmatch(compact):
            return compact
    return None


def table_to_markdown(rows: Sequence[Sequence[Any]]) -> str:
    """Render rectangular-ish table cells as escaped GitHub Markdown."""

    cleaned: list[list[str]] = []
    for row in rows:
        cleaned.append([_table_cell(cell) for cell in row])
    if not cleaned:
        return ""
    width = max(len(row) for row in cleaned)
    if width == 0:
        return ""
    for row in cleaned:
        row.extend([""] * (width - len(row)))
    header = cleaned[0]
    divider = ["---"] * width
    body = cleaned[1:]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(divider) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in body)
    return "\n".join(lines)


def _table_cell(value: Any) -> str:
    if value is None:
        return ""
    text = clean_text(value).replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("|", "\\|").replace("\n", "<br>")
    return collapse_whitespace(text)


def chapters_from_entries(
    entries: Iterable[tuple[int, int, str]], page_count: int
) -> list[Chapter]:
    """Build a stable chapter tree from ``(start_page, level, title)`` entries."""

    normalized: list[tuple[int, int, str]] = []
    seen: set[tuple[int, int, str]] = set()
    for start_page, level, title in entries:
        try:
            start_page = int(start_page)
            level = int(level)
        except (TypeError, ValueError):
            continue
        clean_title = collapse_whitespace(clean_text(title))
        if (
            not clean_title
            or level < 1
            or start_page < 1
            or start_page > page_count
        ):
            continue
        key = (start_page, level, clean_title.casefold())
        if key in seen:
            continue
        seen.add(key)
        normalized.append((start_page, level, clean_title))

    if not normalized:
        return []
    normalized.sort(key=lambda item: (item[0], item[1], item[2]))
    chapters: list[Chapter] = []
    stack: list[tuple[int, str]] = []
    for index, (start_page, level, title) in enumerate(normalized):
        chapter_id = f"ch-{index + 1:03d}"
        while stack and stack[-1][0] >= level:
            stack.pop()
        parent_id = stack[-1][1] if stack else None
        end_page = page_count
        for next_page, next_level, _next_title in normalized[index + 1 :]:
            if next_page <= start_page:
                continue
            if next_level <= level:
                end_page = max(start_page, next_page - 1)
                break
        chapters.append(
            Chapter(
                id=chapter_id,
                title=title,
                level=level,
                start_page=start_page,
                end_page=end_page,
                parent_id=parent_id,
            )
        )
        stack.append((level, chapter_id))
    return chapters


def chapters_from_outline(
    toc: Iterable[Sequence[Any]], page_count: int
) -> list[Chapter]:
    """Convert a PDF outline ``[(level, title, page), ...]`` to chapters."""

    entries: list[tuple[int, int, str]] = []
    for item in toc:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        try:
            level = int(item[0])
            page = int(item[2])
        except (TypeError, ValueError):
            continue
        entries.append((page, level, clean_text(item[1])))
    return chapters_from_entries(entries, page_count)

def chapters_from_heading_blocks(pages: Sequence[Any], page_count: int) -> list[Chapter]:
    """Create chapter boundaries from already-classified heading blocks."""

    entries: list[tuple[int, int, str]] = []
    for page in pages:
        for block in page.blocks:
            if block.kind == "heading" and block.text.strip():
                entries.append(
                    (
                        page.pdf_page,
                        max(1, min(6, block.level or 1)),
                        block.text,
                    )
                )
    return chapters_from_entries(entries, page_count)

def count_text_pages(pages: Sequence[Any]) -> int:
    return sum(1 for page in pages if page.status == "text")


def resolve_executable(executable: str) -> str | None:
    """Resolve a CLI dependency even under a minimal agent PATH."""

    expanded = os.path.expanduser(str(executable or "").strip())
    if not expanded:
        return None
    if os.path.dirname(expanded):
        path = Path(expanded)
        return str(path) if path.is_file() and os.access(path, os.X_OK) else None
    found = shutil.which(expanded)
    if found:
        return found
    for directory in (
        Path.home() / ".local" / "bin",
        Path.home() / "anaconda3" / "bin",
        Path.home() / "miniconda3" / "bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
    ):
        candidate = directory / expanded
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def block_text(blocks: Sequence[FlowBlock]) -> str:
    return "\n".join(block.text for block in blocks if block.text.strip()).strip()
