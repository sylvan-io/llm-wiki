from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pdf_fixture import write_blank_pdf, write_simple_book_pdf

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_ROOT / "scripts"


def run_script(name: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name), *args],
        text=True,
        capture_output=True,
        cwd=SKILL_ROOT,
        check=False,
    )


class ImportPDFTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.base = Path(self.tempdir.name)
        self.root = self.base / "wiki"
        result = run_script(
            "init_wiki.py",
            "--root",
            str(self.root),
            "--title",
            "PDF Test",
            "--date",
            "2026-12-13",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.pdf = write_simple_book_pdf(self.base / "book.pdf")

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_pdf_import_creates_structured_derived_files_and_queue(self) -> None:
        result = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "poppler",
            "--json",
            str(self.pdf),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["imported"], 1)
        item = report["results"][0]
        self.assertIn("raw/documents/pdf/", item["path"])
        self.assertTrue((self.root / item["path"] / "document.pdf").is_file())

        derived = item["derived_path"]
        self.assertTrue(derived)
        content = self.root / derived
        self.assertTrue(content.is_file())
        self.assertIn("<!-- pdf-page: 1 -->", content.read_text(encoding="utf-8"))

        extraction_root = content.parent
        self.assertTrue((extraction_root / "manifest.json").is_file())
        self.assertTrue((extraction_root / "structure.json").is_file())
        self.assertTrue(list((extraction_root / "chapters").glob("*.md")))
        self.assertTrue(list((extraction_root / "pages").glob("*.txt")))

        source_page = (self.root / item["source_page"]).read_text(encoding="utf-8")
        self.assertIn("extraction_status:", source_page)
        self.assertIn("structure_status: degraded", source_page)
        self.assertIn("p. ", source_page)
        self.assertIn("PDF p.", source_page)
        queue_files = list((self.root / ".compile-queue").glob("*.json"))
        self.assertTrue(queue_files)
        queue = json.loads(queue_files[0].read_text(encoding="utf-8"))
        self.assertEqual(queue["extraction_status"], "success")
        self.assertIn("structure_path", queue)
        lint = run_script("lint_wiki.py", "--root", str(self.root))
        self.assertEqual(lint.returncode, 0, lint.stdout + lint.stderr)

    def test_pdf_import_duplicate_is_skipped(self) -> None:
        first = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "poppler",
            "--json",
            str(self.pdf),
        )
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        first_item = json.loads(first.stdout)["results"][0]
        first_source = (self.root / first_item["source_page"]).read_text(encoding="utf-8")
        manifests_before = list(
            (self.root / "raw/derived").glob("**/extractions/*/manifest.json")
        )
        queues_before = list((self.root / ".compile-queue").glob("*.json"))
        second = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "poppler",
            "--json",
            str(self.pdf),
        )
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        report = json.loads(second.stdout)
        self.assertEqual(report["skipped"], 1)
        self.assertEqual(report["imported"], 0)
        second_item = report["results"][0]
        self.assertEqual(first_item["path"], second_item["path"])
        self.assertEqual(
            len(list((self.root / "raw/derived").glob("**/extractions/*/manifest.json"))),
            len(manifests_before),
        )
        self.assertEqual(
            len(list((self.root / ".compile-queue").glob("*.json"))),
            len(queues_before),
        )
        self.assertEqual(
            first_source,
            (self.root / first_item["source_page"]).read_text(encoding="utf-8"),
        )

    def test_pdf_source_page_does_not_invent_author_or_publication(self) -> None:
        result = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "poppler",
            "--json",
            str(self.pdf),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        item = json.loads(result.stdout)["results"][0]
        source_page = (self.root / item["source_page"]).read_text(encoding="utf-8")
        frontmatter = source_page.split("---", 2)[1]
        self.assertNotIn("published:", frontmatter)
        self.assertNotIn("publisher_entity:", frontmatter)
        self.assertNotIn("author_entity:", frontmatter)
        self.assertIn("- 作者：未标注", source_page)
        self.assertIn("- 发布时间：未标注", source_page)

    def test_pdf_reextract_creates_a_new_version(self) -> None:
        first = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "poppler",
            "--json",
            str(self.pdf),
        )
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        first_item = json.loads(first.stdout)["results"][0]
        first_extraction = (self.root / first_item["derived_path"]).parent

        second = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "poppler",
            "--reextract",
            "--json",
            str(self.pdf),
        )
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        second_item = json.loads(second.stdout)["results"][0]
        second_extraction = (self.root / second_item["derived_path"]).parent
        self.assertEqual(first_item["path"], second_item["path"])
        self.assertNotEqual(first_extraction, second_extraction)
        self.assertEqual(first_extraction.parent, second_extraction.parent)
        self.assertTrue(first_extraction.is_dir())
        self.assertTrue(second_extraction.is_dir())
        source_page = (self.root / second_item["source_page"]).read_text(encoding="utf-8")
        self.assertIn(second_item["derived_path"], source_page)
        self.assertNotIn(first_item["derived_path"], source_page)

    def test_no_text_layer_pdf_preserves_source_and_reports_gap(self) -> None:
        blank = write_blank_pdf(self.base / "blank.pdf")
        result = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "poppler",
            "--json",
            str(blank),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        item = json.loads(result.stdout)["results"][0]
        self.assertEqual(item["extraction_status"], "no_text_layer")
        self.assertIsNone(item["derived_path"])
        self.assertEqual(item["pdf_page_count"], 1)
        self.assertIsNone(item.get("structure_path"))
        self.assertIn("no text layer", item["extraction_error"].casefold())
        self.assertTrue((self.root / item["path"] / "document.pdf").is_file())
        source_page = (self.root / item["source_page"]).read_text(encoding="utf-8")
        self.assertIn("extraction_status: no_text_layer", source_page)
        self.assertIn("提取错误：", source_page)

    @unittest.skipUnless(
        importlib.util.find_spec("pymupdf") is not None,
        "PyMuPDF is not installed",
    )
    def test_pymupdf_json_report_is_clean(self) -> None:
        result = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "pymupdf",
            "--json",
            str(self.pdf),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["imported"], 1)
        self.assertGreaterEqual(report["results"][0]["chapter_count"], 2)

    def test_extract_only_skips_wiki_pages_and_queue(self) -> None:
        index_before = (self.root / "wiki/index.md").read_text(encoding="utf-8")
        log_before = (self.root / "wiki/log.md").read_text(encoding="utf-8")
        result = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "poppler",
            "--extract-only",
            "--json",
            str(self.pdf),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        item = json.loads(result.stdout)["results"][0]
        self.assertNotIn("source_page", item)
        self.assertNotIn("queue", item)
        self.assertTrue((self.root / item["derived_path"]).is_file())
        self.assertFalse(list((self.root / "wiki/sources").glob("*.md")))
        self.assertFalse(list((self.root / ".compile-queue").glob("*.json")))
        self.assertEqual(index_before, (self.root / "wiki/index.md").read_text(encoding="utf-8"))
        self.assertEqual(log_before, (self.root / "wiki/log.md").read_text(encoding="utf-8"))

    @unittest.skipUnless(
        importlib.util.find_spec("pypdf") is not None,
        "pypdf is not installed",
    )
    def test_pypdf_text_only_fallback(self) -> None:
        result = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "pypdf",
            "--json",
            str(self.pdf),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        item = report["results"][0]
        self.assertEqual(item["extraction_backend"], "pypdf")
        self.assertEqual(item["structure_status"], "text_only")

    def test_batch_directory_imports_each_pdf(self) -> None:
        batch = self.base / "batch"
        write_simple_book_pdf(batch / "book.pdf")
        write_blank_pdf(batch / "blank.pdf")
        result = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "poppler",
            "--json",
            str(batch),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["input_count"], 2)
        self.assertEqual(report["imported"], 2)
        statuses = {item["extraction_status"] for item in report["results"]}
        self.assertEqual(statuses, {"success", "no_text_layer"})

    def test_batch_metadata_override_is_rejected(self) -> None:
        first = write_simple_book_pdf(self.base / "one.pdf")
        second = write_simple_book_pdf(self.base / "two.pdf")
        result = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--title",
            "Ambiguous",
            str(first),
            str(second),
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("多个 PDF", result.stderr)

    def test_cli_metadata_overrides_embedded_pdf_metadata(self) -> None:
        embedded = write_simple_book_pdf(
            self.base / "embedded.pdf", with_metadata=True
        )
        result = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "poppler",
            "--title",
            "CLI Title",
            "--author",
            "CLI Author",
            "--json",
            str(embedded),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        item = json.loads(result.stdout)["results"][0]
        content = (self.root / item["derived_path"]).read_text(encoding="utf-8")
        source_page = (self.root / item["source_page"]).read_text(encoding="utf-8")
        self.assertIn("# CLI Title", content)
        self.assertNotIn("# Embedded Title", content)
        self.assertIn("# CLI Title", source_page)
        self.assertIn("- 作者：CLI Author", source_page)

    @unittest.skipUnless(
        importlib.util.find_spec("pymupdf") is not None,
        "PyMuPDF is not installed",
    )
    def test_encrypted_pdf_is_reported_without_decryption(self) -> None:
        import pymupdf

        encrypted = self.base / "encrypted.pdf"
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Secret", fontsize=12)
        doc.save(
            encrypted,
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            owner_pw="owner",
            user_pw="secret",
        )
        doc.close()

        result = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "pymupdf",
            "--json",
            str(encrypted),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        item = json.loads(result.stdout)["results"][0]
        self.assertEqual(item["extraction_status"], "encrypted")
        self.assertIsNone(item["derived_path"])
        source_page = (self.root / item["source_page"]).read_text(encoding="utf-8")
        self.assertIn("extraction_status: encrypted", source_page)

    @unittest.skipUnless(
        importlib.util.find_spec("pymupdf") is not None,
        "PyMuPDF is not installed",
    )
    def test_mixed_text_and_scanned_pages_are_partial(self) -> None:
        import pymupdf

        mixed = self.base / "mixed.pdf"
        doc = pymupdf.open()
        first = doc.new_page()
        first.insert_text((72, 72), "Chapter 1", fontsize=20)
        first.insert_text((72, 110), "Extractable text.", fontsize=11)
        doc.new_page()
        doc.save(mixed)
        doc.close()

        result = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "pymupdf",
            "--json",
            str(mixed),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        item = json.loads(result.stdout)["results"][0]
        self.assertEqual(item["extraction_status"], "partial")
        self.assertEqual(item["text_page_count"], 1)
        self.assertEqual(item["pdf_page_count"], 2)
        self.assertIsNotNone(item["derived_path"])

    def test_runtime_extraction_failure_returns_nonzero_and_preserves_source(self) -> None:
        invalid = self.base / "invalid.pdf"
        invalid.write_bytes(b"%PDF-1.4\nthis is not a valid pdf\n")
        result = run_script(
            "import_pdf.py",
            "--root",
            str(self.root),
            "--backend",
            "poppler",
            "--json",
            str(invalid),
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        item = json.loads(result.stdout)["results"][0]
        self.assertEqual(item["extraction_status"], "failed")
        self.assertTrue((self.root / item["path"] / "document.pdf").is_file())
        self.assertIn("提取错误：", (self.root / item["source_page"]).read_text(encoding="utf-8"))

    def test_pdf_doctor_reports_poppler(self) -> None:
        result = run_script("import_pdf.py", "--doctor", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        backends = json.loads(result.stdout)
        names = {item["name"] for item in backends}
        self.assertIn("poppler", names)


if __name__ == "__main__":
    unittest.main()
