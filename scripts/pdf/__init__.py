"""Deterministic, dependency-lazy PDF extraction for LLM Wiki."""

from __future__ import annotations

from .backends.base import (
    BackendRunError,
    BackendUnavailable,
    EncryptedPDFError,
    InvalidPDFError,
    NoTextLayerError,
    PDFBackendError,
)
from .models import (
    AttemptRecord,
    BackendAvailability,
    Chapter,
    FlowBlock,
    PDFDocumentModel,
    PDFExtractResult,
    PDFMetadata,
    PageModel,
    TableData,
)
from .options import PDFExtractOptions
from .render import RenderResult, render_document
from .service import doctor, extract_pdf, probe_pdf_metadata

__all__ = [
    "AttemptRecord",
    "BackendAvailability",
    "BackendRunError",
    "BackendUnavailable",
    "Chapter",
    "EncryptedPDFError",
    "FlowBlock",
    "InvalidPDFError",
    "NoTextLayerError",
    "PDFBackendError",
    "PDFDocumentModel",
    "PDFExtractOptions",
    "PDFExtractResult",
    "PDFMetadata",
    "PageModel",
    "RenderResult",
    "TableData",
    "doctor",
    "extract_pdf",
    "probe_pdf_metadata",
    "render_document",
]
