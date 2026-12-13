"""PDF extraction backend implementations."""

from __future__ import annotations

from .base import (
    BackendRunError,
    BackendUnavailable,
    EncryptedPDFError,
    InvalidPDFError,
    NoTextLayerError,
    PDFBackend,
    PDFBackendError,
)
from .poppler_backend import PopplerBackend
from .pymupdf_backend import PyMuPDFBackend
from .pypdf_backend import PyPDFBackend

__all__ = [
    "BackendRunError",
    "BackendUnavailable",
    "EncryptedPDFError",
    "InvalidPDFError",
    "NoTextLayerError",
    "PDFBackend",
    "PDFBackendError",
    "PopplerBackend",
    "PyMuPDFBackend",
    "PyPDFBackend",
]
