"""PDF extraction options."""

from __future__ import annotations

from dataclasses import dataclass


BACKEND_CHOICES = ("auto", "pymupdf", "poppler", "pypdf")


@dataclass
class PDFExtractOptions:
    """Options used to select a backend and produce one extraction version."""

    backend: str = "auto"
    reextract: bool = False
    timeout: float = 600.0
    include_tables: bool = True
    include_captions: bool = True
    cleanup: bool = True
    title_hint: str | None = None
    author_hint: str | None = None
    language_hint: str | None = None

    def __post_init__(self) -> None:
        self.backend = str(self.backend or "auto").strip().lower()
        if self.backend not in BACKEND_CHOICES:
            raise ValueError(
                f"unsupported PDF backend {self.backend!r}; "
                f"expected one of {', '.join(BACKEND_CHOICES)}"
            )
        if self.timeout <= 0:
            raise ValueError("PDF extraction timeout must be positive")
