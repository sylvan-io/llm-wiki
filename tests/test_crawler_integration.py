from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

from scripts.crawler.cli import _finish_run, _prepare_wiki, build_parser
from scripts.crawler.models import CrawlItemResult, CrawlStatus, CrawlSummary, VideoRef
from scripts.crawler.platforms.youtube import YoutubeMediaDownloader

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


def write_bundle(bundle: Path) -> None:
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


class CrawlerIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name) / "wiki"
        result = run_script(
            "init_wiki.py",
            "--root",
            str(self.root),
            "--title",
            "Crawler Test",
            "--date",
            "2026-12-12",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_cli_accepts_wiki_root_without_external_importer_path(self) -> None:
        args = build_parser().parse_args(
            [
                "crawl",
                "https://youtu.be/BaW_jenozKc",
                "--wiki-root",
                str(self.root),
                "--asr-model",
                "base",
            ]
        )
        self.assertEqual(args.wiki_root, self.root)
        self.assertEqual(args.asr_model, "base")
        self.assertEqual(args.asr_executable, "faster-whisper")
        self.assertFalse(hasattr(args, "llm_wiki_script"))

    def test_wiki_run_uses_crawler_inbox(self) -> None:
        args = Namespace(wiki_root=self.root, output=None)
        run = _prepare_wiki(args)
        self.assertIsNotNone(run)
        assert run is not None
        self.assertEqual(run.root, self.root.resolve())
        self.assertEqual(run.batch_dir.parent, self.root.resolve() / ".inbox" / "crawler")
        self.assertTrue(run.batch_dir.is_dir())

    def test_finish_run_calls_importer_in_process(self) -> None:
        args = Namespace(
            wiki_root=self.root,
            output=None,
            asr_model="base",
            asr_language="zh",
            no_transcribe=True,
        )
        run = _prepare_wiki(args)
        assert run is not None
        bundle = run.batch_dir / "公众号_abcd1234" / "2026-12-12_文章_abc123"
        write_bundle(bundle)
        summary = CrawlSummary(
            results=[
                CrawlItemResult(
                    status=CrawlStatus.SUCCESS,
                    title="示例文章",
                    url="https://mp.weixin.qq.com/s/example",
                    path=str(bundle),
                )
            ]
        )

        exit_code = _finish_run(args, summary, run)
        self.assertEqual(exit_code, 0)
        self.assertTrue((self.root / "wiki/sources/wechat-article-abc123.md").is_file())
        self.assertEqual(len(list((self.root / "wiki/entities").glob("*.md"))), 2)
        self.assertEqual(len(list((self.root / ".compile-queue").glob("*.json"))), 1)

    def test_youtube_downloader_fetches_subtitles_best_effort(self) -> None:
        fake_bin = Path(self.tempdir.name) / "fake-bin"
        fake_bin.mkdir()
        fake_ytdlp = fake_bin / "yt-dlp"
        fake_ytdlp.write_text(
            "#!/bin/sh\n"
            "out=''\n"
            "skip=0\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  if [ \"$1\" = '--paths' ]; then shift; out=\"$1\"; fi\n"
            "  if [ \"$1\" = '--skip-download' ]; then skip=1; fi\n"
            "  shift\n"
            "done\n"
            "if [ \"$skip\" = 1 ]; then\n"
            "  printf '1\\n00:00:01,000 --> 00:00:02,000\\n字幕。\\n' "
            "> \"$out/video123.zh.srt\"\n"
            "else\n"
            "  printf 'video' > \"$out/video123.mp4\"\n"
            "  printf '%s\\n' \"$out/video123.mp4\"\n"
            "fi\n",
            encoding="utf-8",
        )
        os.chmod(fake_ytdlp, 0o755)
        destination = Path(self.tempdir.name) / "download"
        downloader = YoutubeMediaDownloader(
            yt_dlp_path=str(fake_ytdlp),
            ffmpeg_path="ffmpeg",
        )
        video = VideoRef(
            external_id="video123",
            title="示例视频",
            url="https://www.youtube.com/watch?v=video123",
            canonical_url="https://www.youtube.com/watch?v=video123",
        )
        downloaded = downloader.download(video, destination)
        self.assertEqual(downloaded.name, "video123.mp4")
        self.assertTrue((destination / "video123.zh.srt").is_file())


if __name__ == "__main__":
    unittest.main()
