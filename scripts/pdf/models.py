"""Data contracts shared by PDF extraction backends and renderers."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


EXTRACTION_STATUSES = frozenset(
    {"success", "partial", "no_text_layer", "encrypted", "failed"}
)
STRUCTURE_STATUSES = frozenset({"structured", "degraded", "text_only"})


@dataclass
class BackendAvailability:
    """Runtime availability information for one PDF backend."""

    backend: str
    available: bool
    version: str | None = None
    executable: str | None = None
    reason: str | None = None
    capabilities: dict[str, bool] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AttemptRecord:
    """One backend attempt in an automatic fallback sequence."""

    backend: str
    status: str
    version: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PDFMetadata:
    """Normalized PDF document metadata."""

    title: str | None = None
    author: str | None = None
    subject: str | None = None
    keywords: str | None = None
    creator: str | None = None
    producer: str | None = None
    creation_date: str | None = None
    modification_date: str | None = None
    language: str | None = None
    page_count: int = 0
    encrypted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FlowBlock:
    """A logical text block in page reading order."""

    id: str
    kind: str
    page_index: int
    text: str
    level: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    confidence: str | None = None
    caption_type: str | None = None
    style: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TableData:
    """A table extracted from a page, including its Markdown rendering."""

    id: str
    page_index: int
    rows: list[list[str]] = field(default_factory=list)
    markdown: str = ""
    bbox: tuple[float, float, float, float] | None = None
    status: str = "unsupported"
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PageModel:
    """Normalized page text and its structured flow blocks."""

    pdf_page: int
    printed_page: str | None = None
    width: float = 0.0
    height: float = 0.0
    status: str = "text"
    text: str = ""
    blocks: list[FlowBlock] = field(default_factory=list)
    tables: list[TableData] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Chapter:
    """A chapter or section boundary, using one-based physical page numbers."""

    id: str
    title: str
    level: int
    start_page: int
    end_page: int
    parent_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PDFDocumentModel:
    """Backend-independent extracted PDF document."""

    metadata: PDFMetadata
    backend: str
    backend_version: str
    structure_status: str = "degraded"
    outline_source: str = "none"
    pages: list[PageModel] = field(default_factory=list)
    chapters: list[Chapter] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    cleanup: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def text_page_count(self) -> int:
        return sum(1 for page in self.pages if page.status == "text")

    @property
    def table_count(self) -> int:
        return sum(len(page.tables) for page in self.pages)

    @property
    def figure_caption_count(self) -> int:
        return sum(
            1
            for page in self.pages
            for block in page.blocks
            if block.kind == "caption" and block.caption_type == "figure"
        )


@dataclass
class PDFExtractResult:
    """Result returned by :func:`scripts.pdf.service.extract_pdf`."""

    source_path: str
    source_sha256: str
    output_root: str
    extraction_status: str
    structure_status: str
    backend: str | None = None
    backend_version: str | None = None
    extraction_dir: str | None = None
    content_path: str | None = None
    structure_path: str | None = None
    manifest_path: str | None = None
    latest_path: str | None = None
    page_count: int = 0
    text_page_count: int = 0
    chapter_count: int = 0
    table_count: int = 0
    figure_caption_count: int = 0
    outline_source: str = "none"
    printed_page_labels: bool = False
    warnings: list[str] = field(default_factory=list)
    attempts: list[AttemptRecord] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.extraction_status in {"success", "partial"}

    @property
    def status(self) -> str:
        return self.extraction_status

    @property
    def derived_path(self) -> str | None:
        return self.content_path

    @property
    def extraction_backend(self) -> str | None:
        return self.backend

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
