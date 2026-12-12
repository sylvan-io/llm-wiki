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
