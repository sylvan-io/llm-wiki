from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_ROOT / "scripts"


def run_script(
    name: str,
    *args: str,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name), *args],
        text=True,
        capture_output=True,
        cwd=SKILL_ROOT,
        env=env,
        check=False,
    )


def write_article_bundle(inbox: Path) -> Path:
    bundle = inbox / "公众号_abcd1234" / "2026-12-12_文章_abc123"
    (bundle / "assets").mkdir(parents=True)
    (bundle / "article.md").write_text("# 示例文章\n\n正文内容。\n", encoding="utf-8")
    (bundle / "assets" / "image-001.jpg").write_bytes(b"image")
    metadata = {
        "schema_version": 1,
        "platform": "wechat",
        "account": {
            "name": "测试公众号",
            "external_id": "biz-value",
            "source_url": "https://mp.weixin.qq.com/s/example",
        },
        "article": {
            "external_id": "abc123",
            "title": "示例文章",
            "url": "https://mp.weixin.qq.com/s/example",
            "canonical_url": "https://mp.weixin.qq.com/s/example",
            "published_at": "2026-12-12T10:00:00+08:00",
            "author": "作者甲",
            "cover_url": "",
        },
        "captured_at": "2026-12-12T11:00:00+08:00",
        "markdown_file": "article.md",
        "assets": [],
        "warnings": [],
    }
    (bundle / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False), encoding="utf-8"
    )
    return bundle


def rewrite_article_identity(bundle: Path, *, external_id: str, title: str) -> None:
    metadata_path = bundle / "metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["article"]["external_id"] = external_id
    metadata["article"]["title"] = title
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    (bundle / "article.md").write_text(f"# {title}\n\n正文内容。\n", encoding="utf-8")


def write_video_bundle(inbox: Path) -> Path:
    bundle = inbox / "AI频道_1234abcd" / "2026-12-12_视频_video123"
    bundle.mkdir(parents=True)
    (bundle / "video.mp4").write_bytes(b"video")
    (bundle / "cover.jpg").write_bytes(b"cover")
    metadata = {
        "schema_version": 1,
        "platform": "youtube",
        "account": {
            "name": "测试频道",
            "external_id": "UC-test",
            "source_url": "https://www.youtube.com/channel/UC-test",
        },
        "video": {
            "external_id": "video123",
            "title": "示例视频",
            "url": "https://www.youtube.com/watch?v=video123",
            "canonical_url": "https://www.youtube.com/watch?v=video123",
            "published_at": "2026-12-12T10:00:00+08:00",
            "author": "测试频道",
            "author_id": "UC-test",
            "cover_url": "",
            "description": "",
            "duration_seconds": 10,
        },
        "captured_at": "2026-12-12T11:00:00+08:00",
        "download_info": {"backend": "test"},
        "assets": [],
        "warnings": [],
    }
    (bundle / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False), encoding="utf-8"
    )
    return bundle


class ImportSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.base = Path(self.tempdir.name)
        self.root = self.base / "wiki"
        result = run_script(
            "init_wiki.py",
            "--root",
            str(self.root),
            "--title",
            "Import Test",
            "--date",
            "2026-12-12",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.inbox = self.root / ".inbox" / "crawler" / "batch-1"

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_import_article_creates_source_publisher_and_author_pages(self) -> None:
        bundle = write_article_bundle(self.inbox)
        result = run_script(
            "import_source.py",
            "--root",
            str(self.root),
            "--bundle-root",
            str(self.inbox),
            "--move",
            "--no-transcribe",
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["imported"], 1)
        item = report["results"][0]

        raw_dir = self.root / item["path"]
        self.assertTrue((raw_dir / "article.md").is_file())
        self.assertTrue((raw_dir / "bundle.json").is_file())
        self.assertFalse(bundle.exists())

        source_page = self.root / item["source_page"]
        source_text = source_page.read_text(encoding="utf-8")
        self.assertIn("compile_status: pending", source_text)
        self.assertIn("transcript_status: not_applicable", source_text)

        entities = sorted((self.root / "wiki" / "entities").glob("*.md"))
        self.assertEqual(len(entities), 2)
        combined = "\n".join(path.read_text(encoding="utf-8") for path in entities)
        self.assertIn("entity_type: publisher", combined)
        self.assertIn("entity_type: author", combined)
        self.assertIn("sources/wechat-article-abc123", combined)

        queue_files = list((self.root / ".compile-queue").glob("*.json"))
        self.assertEqual(len(queue_files), 1)
        queue = json.loads(queue_files[0].read_text(encoding="utf-8"))
        self.assertEqual(queue["status"], "pending")
        self.assertIn("wechat-publisher-", queue["publisher_entity"])
        self.assertIn("wechat-author-", queue["author_entity"])

        index = (self.root / "wiki" / "index.md").read_text(encoding="utf-8")
        self.assertIn("sources/wechat-article-abc123", index)
        self.assertIn(queue["publisher_entity"], index)
        self.assertIn(queue["author_entity"], index)

        pending = run_script(
            "compile_queue.py",
            "--root",
            str(self.root),
            "--next",
            "--json",
        )
        self.assertEqual(pending.returncode, 0, pending.stdout + pending.stderr)
        pending_jobs = json.loads(pending.stdout)
        self.assertEqual(len(pending_jobs), 1)
        completed = run_script(
            "compile_queue.py",
            "--root",
            str(self.root),
            "--complete",
            pending_jobs[0]["queue"],
            "--json",
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        source_text = source_page.read_text(encoding="utf-8")
        self.assertIn("compile_status: done", source_text)
        self.assertIn(
            f"## [{date.today().isoformat()}] compile | 示例文章",
            (self.root / "wiki" / "log.md").read_text(encoding="utf-8"),
        )

        lint = run_script("lint_wiki.py", "--root", str(self.root), "--strict")
        self.assertEqual(lint.returncode, 0, lint.stdout + lint.stderr)

    def test_text_output_mode_reports_results_without_json(self) -> None:
        write_article_bundle(self.inbox)
        result = run_script(
            "import_source.py",
            "--root",
            str(self.root),
            "--bundle-root",
            str(self.inbox),
            "--move",
            "--no-transcribe",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[imported] wechat-article-abc123", result.stdout)

    def test_duplicate_content_hash_is_skipped(self) -> None:
        write_article_bundle(self.inbox)
        first = run_script(
            "import_source.py",
            "--root",
            str(self.root),
            "--bundle-root",
            str(self.inbox),
            "--move",
            "--no-transcribe",
            "--json",
        )
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        first_item = json.loads(first.stdout)["results"][0]
        complete = run_script(
            "compile_queue.py",
            "--root",
            str(self.root),
            "--complete",
            first_item["queue"],
        )
        self.assertEqual(complete.returncode, 0, complete.stdout + complete.stderr)

        write_article_bundle(self.inbox)
        second = run_script(
            "import_source.py",
            "--root",
            str(self.root),
            "--bundle-root",
            str(self.inbox),
            "--move",
            "--no-transcribe",
            "--json",
        )
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        report = json.loads(second.stdout)
        self.assertEqual(report["skipped"], 1)
        self.assertEqual(report["imported"], 0)
        source_page = self.root / first_item["source_page"]
        self.assertIn("compile_status: done", source_page.read_text(encoding="utf-8"))

    def test_same_author_is_merged_across_sources(self) -> None:
        first_bundle = write_article_bundle(self.inbox)
        second_bundle = self.inbox / "公众号_abcd1234" / "2026-12-13_文章_def456"
        second_bundle.mkdir(parents=True)
        for name in ("article.md", "metadata.json"):
            (second_bundle / name).write_bytes((first_bundle / name).read_bytes())
        rewrite_article_identity(second_bundle, external_id="def456", title="第二篇文章")

        result = run_script(
            "import_source.py",
            "--root",
            str(self.root),
            "--bundle-root",
            str(self.inbox),
            "--move",
            "--no-transcribe",
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        entities = sorted((self.root / "wiki" / "entities").glob("*.md"))
        self.assertEqual(len(entities), 2)
        combined = "\n".join(path.read_text(encoding="utf-8") for path in entities)
        self.assertIn("sources/wechat-article-abc123", combined)
        self.assertIn("sources/wechat-article-def456", combined)

    def test_video_transcription_writes_srt_and_markdown(self) -> None:
        write_video_bundle(self.inbox)
        fake_asr = self.base / "fake-faster-whisper"
        fake_asr.write_text(
            "#!/bin/sh\n"
            "out=''\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  if [ \"$1\" = '--output_dir' ]; then shift; out=\"$1\"; fi\n"
            "  shift\n"
            "done\n"
            "cat > \"$out/video.srt\" <<'SRT'\n"
            "1\n"
            "00:00:01,000 --> 00:00:03,000\n"
            "第一段内容。\n\n"
            "2\n"
            "00:00:04,000 --> 00:00:06,000\n"
            "第二段内容。\n"
            "SRT\n",
            encoding="utf-8",
        )
        os.chmod(fake_asr, 0o755)

        result = run_script(
            "import_source.py",
            "--root",
            str(self.root),
            "--bundle-root",
            str(self.inbox),
            "--move",
            "--faster-whisper",
            str(fake_asr),
            "--asr-model",
            "base",
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        item = json.loads(result.stdout)["results"][0]
        self.assertEqual(item["transcript_status"], "success")

        derived = self.root / item["derived_path"]
        self.assertTrue(derived.is_file())
        markdown = derived.read_text(encoding="utf-8")
        self.assertIn("## 00:00:01", markdown)
        self.assertIn("第一段内容。", markdown)
        source_page = (self.root / item["source_page"]).read_text(encoding="utf-8")
        self.assertIn("transcript_status: success", source_page)
        self.assertIn("transcript_tool: faster-whisper", source_page)
        self.assertIn("derived_path:", source_page)

    def test_video_uses_sidecar_subtitle_before_asr(self) -> None:
        bundle = write_video_bundle(self.inbox)
        (bundle / "video.zh.srt").write_text(
            "1\n"
            "00:00:02,000 --> 00:00:04,000\n"
            "字幕轨道内容。\n",
            encoding="utf-8",
        )

        result = run_script(
            "import_source.py",
            "--root",
            str(self.root),
            "--bundle-root",
            str(self.inbox),
            "--move",
            "--faster-whisper",
            "definitely-missing-asr",
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        item = json.loads(result.stdout)["results"][0]
        self.assertEqual(item["transcript_status"], "success")
        self.assertEqual(item["transcript_tool"], "sidecar-subtitle")
        derived = self.root / item["derived_path"]
        self.assertIn("字幕轨道内容。", derived.read_text(encoding="utf-8"))
        source_page = (self.root / item["source_page"]).read_text(encoding="utf-8")
        self.assertIn("transcript_tool: sidecar-subtitle", source_page)

    def test_video_falls_back_to_whisper_cli(self) -> None:
        write_video_bundle(self.inbox)
        fake_bin = self.base / "bin"
        fake_bin.mkdir()
        fake_whisper = fake_bin / "whisper"
        fake_whisper.write_text(
            "#!/bin/sh\n"
            "out=''\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  if [ \"$1\" = '--output_dir' ]; then shift; out=\"$1\"; fi\n"
            "  shift\n"
            "done\n"
            "printf '1\\n00:00:01,000 --> 00:00:02,000\\n回退转录成功。\\n' "
            "> \"$out/video.srt\"\n",
            encoding="utf-8",
        )
        os.chmod(fake_whisper, 0o755)
        env = dict(os.environ)
        env["HOME"] = str(self.base / "home")
        env["PATH"] = str(fake_bin)

        result = run_script(
            "import_source.py",
            "--root",
            str(self.root),
            "--bundle-root",
            str(self.inbox),
            "--move",
            "--faster-whisper",
            "missing-faster-whisper",
            "--json",
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        item = json.loads(result.stdout)["results"][0]
        self.assertEqual(item["transcript_status"], "success")
        self.assertEqual(item["transcript_tool"], "openai-whisper")
        derived = self.root / item["derived_path"]
        self.assertIn("回退转录成功。", derived.read_text(encoding="utf-8"))

    def test_reimport_retries_a_failed_video_transcription(self) -> None:
        write_video_bundle(self.inbox)
        isolated_env = dict(os.environ)
        isolated_env["HOME"] = str(self.base / "empty-home")
        isolated_env["PATH"] = ""
        first = run_script(
            "import_source.py",
            "--root",
            str(self.root),
            "--bundle-root",
            str(self.inbox),
            "--faster-whisper",
            "missing-faster-whisper",
            "--json",
            env=isolated_env,
        )
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        first_item = json.loads(first.stdout)["results"][0]
        self.assertEqual(first_item["transcript_status"], "failed")

        fake_bin = self.base / "retry-bin"
        fake_bin.mkdir()
        fake_whisper = fake_bin / "whisper"
        fake_whisper.write_text(
            "#!/bin/sh\n"
            "out=''\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  if [ \"$1\" = '--output_dir' ]; then shift; out=\"$1\"; fi\n"
            "  shift\n"
            "done\n"
            "printf '1\\n00:00:01,000 --> 00:00:03,000\\n重试成功。\\n' "
            "> \"$out/video.srt\"\n",
            encoding="utf-8",
        )
        os.chmod(fake_whisper, 0o755)
        retry_env = dict(os.environ)
        retry_env["HOME"] = str(self.base / "retry-home")
        retry_env["PATH"] = str(fake_bin)
        second = run_script(
            "import_source.py",
            "--root",
            str(self.root),
            "--bundle-root",
            str(self.inbox),
            "--faster-whisper",
            "missing-faster-whisper",
            "--json",
            env=retry_env,
        )
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(json.loads(second.stdout)["skipped"], 1)
        source_page = self.root / first_item["source_page"]
        source_text = source_page.read_text(encoding="utf-8")
        self.assertIn("transcript_status: success", source_text)
        self.assertIn("transcript_tool: openai-whisper", source_text)
        derived = self.root / "raw" / "derived" / first_item["source_key"]
        transcript_files = list(derived.rglob("transcript.md"))
        self.assertEqual(len(transcript_files), 1)
        self.assertIn("重试成功。", transcript_files[0].read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
