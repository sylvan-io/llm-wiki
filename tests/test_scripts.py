from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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


class ScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name) / "target"
        result = run_script(
            "init_wiki.py",
            "--root",
            str(self.root),
            "--title",
            "Test Wiki",
            "--date",
            "2026-12-12",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_initialize_creates_core_structure_and_refuses_overwrite(self) -> None:
        self.assertTrue((self.root / "AGENTS.md").is_file())
        self.assertTrue((self.root / "raw/assets").is_dir())
        self.assertTrue((self.root / "raw/derived").is_dir())
        self.assertTrue((self.root / "wiki/index.md").is_file())
        self.assertTrue((self.root / ".inbox/crawler").is_dir())
        self.assertTrue((self.root / ".compile-queue").is_dir())
        self.assertIn("Test Wiki", (self.root / "AGENTS.md").read_text(encoding="utf-8"))

        second = run_script("init_wiki.py", "--root", str(self.root))
        self.assertEqual(second.returncode, 1)
        self.assertIn("refusing to overwrite", second.stderr)

    def test_search_finds_utf8_content_in_json_mode(self) -> None:
        page = self.root / "wiki/concepts/retrieval-augmented-generation.md"
        page.write_text(
            "---\n"
            'title: "检索增强生成"\n'
            "type: concept\n"
            "status: active\n"
            'created: "2026-12-12"\n'
            'updated: "2026-12-12"\n'
            "tags: []\n"
            "aliases: []\n"
            "sources: []\n"
            "---\n\n"
            "# 检索增强生成\n\n"
            "RAG 在查询时检索外部片段并生成答案。\n",
            encoding="utf-8",
        )
        result = run_script(
            "search_wiki.py",
            "--root",
            str(self.root),
            "--json",
            "RAG",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["matches"][0]["path"], page.relative_to(self.root).as_posix())

    def test_search_reads_raw_text_and_derived_content(self) -> None:
        text_source = self.root / "raw/notes/source.txt"
        derived_source = self.root / "raw/derived/paper/content.md"
        text_source.parent.mkdir(parents=True)
        derived_source.parent.mkdir(parents=True)
        text_source.write_text("原始文本中的关键事实。\n", encoding="utf-8")
        derived_source.write_text(
            "<!-- page: 3 -->\n论文派生文本中的关键事实。\n", encoding="utf-8"
        )

        result = run_script(
            "search_wiki.py",
            "--root",
            str(self.root),
            "--scope",
            "raw",
            "--json",
            "关键事实",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        paths = {match["path"] for match in json.loads(result.stdout)["matches"]}
        self.assertEqual(paths, {"raw/notes/source.txt", "raw/derived/paper/content.md"})

    def test_lint_strict_accepts_consistent_wiki(self) -> None:
        (self.root / "raw/sample.md").write_text(
            "# Sample\n\nA source statement.\n", encoding="utf-8"
        )
        pages = {
            "wiki/sources/sample.md": (
                "---\n"
                'title: "Sample Source"\n'
                "type: source\n"
                "status: active\n"
                'created: "2026-12-12"\n'
                'updated: "2026-12-12"\n'
                "tags: [source]\n"
                "aliases: []\n"
                "sources: []\n"
                'source_path: "raw/sample.md"\n'
                "source_type: note\n"
                "confidence: high\n"
                "---\n\n"
                "# Sample Source\n\n"
                "## 摘要\n\n"
                "见 [[concepts/example|示例概念]] 与 [[topics/overview|主题综述]]。\n"
            ),
            "wiki/concepts/example.md": (
                "---\n"
                'title: "示例概念"\n'
                "type: concept\n"
                "status: active\n"
                'created: "2026-12-12"\n'
                'updated: "2026-12-12"\n'
                "tags: [concept]\n"
                "aliases: []\n"
                'sources: ["sources/sample"]\n'
                "confidence: high\n"
                "---\n\n"
                "# 示例概念\n\n"
                "来源：[[sources/sample|Sample Source]]。\n\n"
                "相关主题：[[topics/overview|主题综述]]。\n"
            ),
            "wiki/topics/overview.md": (
                "---\n"
                'title: "主题综述"\n'
                "type: topic\n"
                "status: active\n"
                'created: "2026-12-12"\n'
                'updated: "2026-12-12"\n'
                "tags: [topic]\n"
                "aliases: []\n"
                'sources: ["sources/sample"]\n'
                "confidence: medium\n"
                "---\n\n"
                "# 主题综述\n\n"
                "围绕 [[concepts/example|示例概念]] 展开。\n"
            ),
        }
        for rel, content in pages.items():
            (self.root / rel).write_text(content, encoding="utf-8")

        (self.root / "wiki/index.md").write_text(
            "# Test Wiki Wiki Index\n\n"
            "## 来源\n- [[sources/sample|Sample Source]] — 示例来源。\n\n"
            "## 概念\n- [[concepts/example|示例概念]] — 示例概念。\n\n"
            "## 主题\n- [[topics/overview|主题综述]] — 示例主题。\n",
            encoding="utf-8",
        )

        result = run_script("lint_wiki.py", "--root", str(self.root), "--strict")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_lint_detects_broken_links(self) -> None:
        page = self.root / "wiki/concepts/example.md"
        page.write_text(
            "---\n"
            'title: "示例"\n'
            "type: concept\n"
            "status: active\n"
            'created: "2026-12-12"\n'
            'updated: "2026-12-12"\n'
            "tags: []\n"
            "aliases: []\n"
            "sources: []\n"
            "---\n\n"
            "[[concepts/missing|不存在]]\n",
            encoding="utf-8",
        )
        result = run_script("lint_wiki.py", "--root", str(self.root))
        self.assertEqual(result.returncode, 1)
        self.assertIn("broken wikilink", result.stdout)

    def test_lint_json_and_strict_mode(self) -> None:
        page = self.root / "wiki/concepts/example.md"
        page.write_text(
            "---\n"
            'title: "示例"\n'
            "type: concept\n"
            "status: active\n"
            'created: "2026-12-12"\n'
            'updated: "2026-12-12"\n'
            "tags: []\n"
            "aliases: []\n"
            "sources: []\n"
            "---\n\n"
            "# 示例\n",
            encoding="utf-8",
        )
        result = run_script(
            "lint_wiki.py", "--root", str(self.root), "--json", "--strict"
        )
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["errors"], 0)
        self.assertGreaterEqual(payload["warnings"], 2)

    def test_initialize_creates_pdf_runtime_dirs(self) -> None:
        self.assertTrue((self.root / "raw/documents/pdf").is_dir())
        self.assertTrue((self.root / ".inbox/pdf").is_dir())

    def test_search_skips_duplicate_pdf_fragments_by_default(self) -> None:
        extraction = self.root / "raw/derived/local-pdf-book/capture/extractions/run"
        (extraction / "chapters").mkdir(parents=True)
        (extraction / "pages").mkdir(parents=True)
        (extraction / "tables").mkdir(parents=True)
        (extraction / "content.md").write_text(
            "<!-- pdf-page: 1 -->\n唯一正文关键词。\n", encoding="utf-8"
        )
        (extraction / "chapters/0001.md").write_text(
            "唯一正文关键词。\n", encoding="utf-8"
        )
        (extraction / "pages/0001.txt").write_text(
            "唯一正文关键词。\n", encoding="utf-8"
        )
        (extraction / "tables/p0001-t01.md").write_text(
            "唯一正文关键词。\n", encoding="utf-8"
        )

        default = run_script(
            "search_wiki.py", "--root", str(self.root), "--scope", "raw", "--json",
            "唯一正文关键词",
        )
        self.assertEqual(default.returncode, 0, default.stdout + default.stderr)
        paths = {item["path"] for item in json.loads(default.stdout)["matches"]}
        self.assertEqual(paths, {extraction.joinpath("content.md").relative_to(self.root).as_posix()})

        expanded = run_script(
            "search_wiki.py", "--root", str(self.root), "--scope", "raw", "--json",
            "--include-fragments", "唯一正文关键词",
        )
        self.assertEqual(expanded.returncode, 0, expanded.stdout + expanded.stderr)
        fragment_paths = {item["path"] for item in json.loads(expanded.stdout)["matches"]}
        self.assertIn(extraction.joinpath("chapters/0001.md").relative_to(self.root).as_posix(), fragment_paths)
        self.assertIn(extraction.joinpath("pages/0001.txt").relative_to(self.root).as_posix(), fragment_paths)

    def test_search_uses_only_latest_pdf_extraction_version(self) -> None:
        capture = self.root / "raw/derived/local-pdf-book/capture"
        old = capture / "extractions/poppler-1-old"
        current = capture / "extractions/pymupdf-1-current"
        (current / "chapters").mkdir(parents=True)
        old.mkdir(parents=True)
        (old / "content.md").write_text("历史版本专属词。\n", encoding="utf-8")
        (old / "manifest.json").write_text(
            '{"warnings":["元数据专属词"]}\n', encoding="utf-8"
        )
        (current / "content.md").write_text("当前版本正文。\n", encoding="utf-8")
        (current / "chapters/0001.md").write_text("当前章节片段。\n", encoding="utf-8")
        (current / "manifest.json").write_text(
            '{"warnings":["元数据专属词"]}\n', encoding="utf-8"
        )
        (capture / "latest.json").write_text(
            json.dumps({"extraction_path": "extractions/pymupdf-1-current"}) + "\n",
            encoding="utf-8",
        )

        historical = run_script(
            "search_wiki.py", "--root", str(self.root), "--scope", "raw", "--json",
            "历史版本专属词",
        )
        self.assertEqual(historical.returncode, 0, historical.stdout + historical.stderr)
        self.assertEqual(json.loads(historical.stdout)["matches"], [])

        metadata = run_script(
            "search_wiki.py", "--root", str(self.root), "--scope", "raw", "--json",
            "元数据专属词",
        )
        self.assertEqual(metadata.returncode, 0, metadata.stdout + metadata.stderr)
        self.assertEqual(json.loads(metadata.stdout)["matches"], [])

        current_result = run_script(
            "search_wiki.py", "--root", str(self.root), "--scope", "raw", "--json",
            "当前版本正文",
        )
        self.assertEqual(current_result.returncode, 0, current_result.stdout + current_result.stderr)
        paths = {item["path"] for item in json.loads(current_result.stdout)["matches"]}
        self.assertEqual(paths, {(current / "content.md").relative_to(self.root).as_posix()})

        fragments = run_script(
            "search_wiki.py", "--root", str(self.root), "--scope", "raw", "--json",
            "--include-fragments", "当前章节片段",
        )
        self.assertEqual(fragments.returncode, 0, fragments.stdout + fragments.stderr)
        fragment_paths = {item["path"] for item in json.loads(fragments.stdout)["matches"]}
        self.assertEqual(fragment_paths, {(current / "chapters/0001.md").relative_to(self.root).as_posix()})

    def test_search_skips_pdf_source_metadata_by_default(self) -> None:
        capture = self.root / "raw/documents/pdf/local-pdf-book/capture"
        capture.mkdir(parents=True)
        (capture / "metadata.json").write_text(
            '{"warnings":["原始元数据专属词"]}\n', encoding="utf-8"
        )
        (capture / "bundle.json").write_text(
            '{"warnings":["原始元数据专属词"]}\n', encoding="utf-8"
        )
        other = self.root / "raw/notes/other.txt"
        other.parent.mkdir(parents=True)
        other.write_text("普通正文，不含目标词。\n", encoding="utf-8")
        result = run_script(
            "search_wiki.py", "--root", str(self.root), "--scope", "raw", "--json",
            "原始元数据专属词",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["matches"], [])

    def test_lint_rejects_missing_derived_path(self) -> None:
        source = self.root / "raw/report.pdf"
        source.write_bytes(b"%PDF-placeholder")
        page = self.root / "wiki/sources/report.md"
        page.write_text(
            "---\n"
            'title: "Report"\n'
            "type: source\n"
            "status: active\n"
            'created: "2026-12-12"\n'
            'updated: "2026-12-12"\n'
            "tags: []\n"
            "aliases: []\n"
            "sources: []\n"
            'source_path: "raw/report.pdf"\n'
            'derived_path: "raw/derived/report/content.md"\n'
            "confidence: high\n"
            "---\n\n"
            "# Report\n",
            encoding="utf-8",
        )
        result = run_script("lint_wiki.py", "--root", str(self.root), "--json")
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        messages = [issue["message"] for issue in payload["issues"]]
        self.assertIn("derived_path does not exist: raw/derived/report/content.md", messages)


if __name__ == "__main__":
    unittest.main()
