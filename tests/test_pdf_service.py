from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pdf_fixture import write_simple_book_pdf
from scripts.pdf.options import PDFExtractOptions
from scripts.pdf.service import extract_pdf


class PDFServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.base = Path(self.tempdir.name)
        self.output = self.base / "derived"

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_failed_reextract_preserves_previous_successful_latest(self) -> None:
        source = write_simple_book_pdf(self.base / "book.pdf")
        first = extract_pdf(
            source,
            self.output,
            PDFExtractOptions(backend="poppler"),
        )
        self.assertEqual(first.extraction_status, "success")
        latest_before = json.loads((self.output / "latest.json").read_text(encoding="utf-8"))

        invalid = self.base / "invalid.pdf"
        invalid.write_bytes(b"%PDF-1.4\nthis is not a valid pdf\n")
        failed = extract_pdf(
            invalid,
            self.output,
            PDFExtractOptions(backend="poppler", reextract=True),
        )
        self.assertEqual(failed.extraction_status, "failed")
        latest_after = json.loads((self.output / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest_after, latest_before)


if __name__ == "__main__":
    unittest.main()
