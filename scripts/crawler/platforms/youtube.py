"""YouTube single-video parsing, metadata lookup, and media download."""

from __future__ import annotations

import json
import importlib.util
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ..errors import ArticleParseError, CrawlerError, InputError
from ..models import AccountRef, VideoRef
from ..utils import SHANGHAI_TZ

_YOUTUBE_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}
_YOUTUBE_SHARE_PUNCTUATION = ".,;:!?)]}，。；：！？）】》」』、"


def _ytdlp_command_prefix(path: str) -> list[str]:
    if path == "yt-dlp" and importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]
    return [path]


@dataclass(frozen=True)
class YoutubeUrlInfo:
    video_id: str
    url: str


@dataclass(frozen=True)
class YoutubeVideoInfo:
    account: AccountRef
    video: VideoRef


def extract_youtube_url(value: str) -> str:
    match = _YOUTUBE_URL_RE.search(value or "")
    if match is None:
        raise InputError(f"未找到 YouTube 链接: {value}")
    return match.group(0).rstrip(_YOUTUBE_SHARE_PUNCTUATION)


def parse_youtube_url(value: str) -> YoutubeUrlInfo:
    url = extract_youtube_url(value)
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() not in {"http", "https"}:
        raise InputError(f"仅支持 http/https YouTube 链接: {url}")
    if host != "youtu.be" and host not in _YOUTUBE_HOSTS and not host.endswith(
        ".youtube.com"
    ):
        raise InputError(f"不是 YouTube 链接: {url}")

    video_id = ""
    if host == "youtu.be":
        video_id = parts.path.strip("/").split("/", 1)[0]
    else:
        path_parts = [part for part in parts.path.split("/") if part]
        if parts.path.rstrip("/") == "/watch":
            values = parse_qs(parts.query).get("v", [])
            video_id = values[0] if values else ""
        elif path_parts and path_parts[0] in {"shorts", "embed", "live", "v"}:
            if len(path_parts) > 1:
                video_id = path_parts[1]
        elif path_parts and path_parts[0] == "watch":
            values = parse_qs(parts.query).get("v", [])
            video_id = values[0] if values else ""

    if not _YOUTUBE_ID_RE.fullmatch(video_id):
        raise InputError(f"无法识别 YouTube 单视频 ID: {url}")
    return YoutubeUrlInfo(
        video_id=video_id,
        url=f"https://www.youtube.com/watch?v={video_id}",
    )


def _parse_upload_date(value: object) -> datetime | None:
    text = str(value or "").strip()
    if re.fullmatch(r"\d{8}", text):
        try:
            return datetime.strptime(text, "%Y%m%d").replace(tzinfo=SHANGHAI_TZ)
        except ValueError:
            return None
    return None


class YoutubeAdapter:
    """Use yt-dlp's JSON metadata without downloading media."""

    def __init__(
        self,
        *,
        yt_dlp_path: str = "yt-dlp",
        timeout: float = 60.0,
    ) -> None:
        self.yt_dlp_path = yt_dlp_path
        self._ytdlp_command = _ytdlp_command_prefix(yt_dlp_path)
        self.timeout = timeout

    def _run_metadata(self, url: str) -> dict[str, Any]:
        command = [
            *self._ytdlp_command,
            "--dump-single-json",
            "--skip-download",
            "--no-playlist",
            "--no-warnings",
            "--no-cache-dir",
            "--socket-timeout",
            "30",
            url,
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise CrawlerError(
                "未找到 yt-dlp，请安装后重试或在 youtube.yt_dlp_path 中指定路径"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise CrawlerError("yt-dlp 获取 YouTube 视频信息超时") from exc
        except OSError as exc:
            raise CrawlerError(f"无法执行 yt-dlp: {exc}") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise ArticleParseError(
                "yt-dlp 获取 YouTube 视频信息失败: " + detail[-1200:]
            )
        try:
            data = json.loads(result.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise ArticleParseError("yt-dlp 返回了无效视频信息 JSON") from exc
        if not isinstance(data, dict) or not data.get("id"):
            raise ArticleParseError("yt-dlp 未返回有效的 YouTube 视频信息")
        return data

    def fetch_video(self, url: str) -> YoutubeVideoInfo:
        info = parse_youtube_url(url)
        data = self._run_metadata(info.url)
        video_id = str(data.get("id") or "")
        if video_id != info.video_id:
            raise ArticleParseError(
                f"YouTube 返回的视频 ID 与链接不一致: {video_id} != {info.video_id}"
            )

        channel = str(
            data.get("channel") or data.get("uploader") or "YouTube"
        ).strip() or "YouTube"
        channel_id = str(
            data.get("channel_id")
            or data.get("uploader_id")
            or data.get("channel_url")
            or channel
        )
        title = str(data.get("title") or "").strip() or f"YouTube 视频 {video_id}"
        description = str(data.get("description") or "").strip()
        canonical_url = f"https://www.youtube.com/watch?v={video_id}"
        published = _parse_upload_date(data.get("upload_date"))
        if published is None:
            timestamp = data.get("timestamp")
            if isinstance(timestamp, (int, float)) and timestamp > 0:
                published = datetime.fromtimestamp(timestamp, tz=SHANGHAI_TZ)
        duration_value = data.get("duration")
        try:
            duration = int(round(float(duration_value))) if duration_value else None
        except (TypeError, ValueError):
            duration = None

        video = VideoRef(
            external_id=video_id,
            title=title,
            url=str(data.get("webpage_url") or info.url),
            canonical_url=canonical_url,
            published_at=published,
            author=channel,
            author_id=channel_id,
            cover_url=str(data.get("thumbnail") or "").strip(),
            description=description,
            duration_seconds=duration,
        )
        account = AccountRef(
            platform="youtube",
            name=channel,
            external_id=channel_id,
            source_url=str(data.get("channel_url") or canonical_url),
        )
        return YoutubeVideoInfo(account=account, video=video)


class YoutubeMediaDownloader:
    """Download YouTube media through yt-dlp into a staging directory."""

    def __init__(
        self,
        *,
        yt_dlp_path: str = "yt-dlp",
        ffmpeg_path: str = "ffmpeg",
        format_selector: str = "bv*+ba/b",
        subtitle_languages: str = "zh.*,en.*",
        timeout: float = 900.0,
        max_bytes: int = 4 * 1024 * 1024 * 1024,
    ) -> None:
        self.yt_dlp_path = yt_dlp_path
        self._ytdlp_command = _ytdlp_command_prefix(yt_dlp_path)
        resolved_ffmpeg = shutil.which(ffmpeg_path) if ffmpeg_path else None
        self.ffmpeg_path = resolved_ffmpeg or ffmpeg_path
        self.format_selector = format_selector
        self.subtitle_languages = subtitle_languages
        self.timeout = timeout
        self.max_bytes = max_bytes

    def _run(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise CrawlerError(
                "未找到 yt-dlp，请安装后重试或在 youtube.yt_dlp_path 中指定路径"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise CrawlerError("yt-dlp 下载 YouTube 视频超时") from exc
        except OSError as exc:
            raise CrawlerError(f"无法执行 yt-dlp: {exc}") from exc

    def download(self, video: VideoRef, destination: Path) -> Path:
        destination.mkdir(parents=True, exist_ok=True)
        command = [
            *self._ytdlp_command,
            "--no-playlist",
            "--no-warnings",
            "--no-cache-dir",
            "--no-part",
            "--newline",
            "--retries",
            "3",
            "--fragment-retries",
            "3",
            "--socket-timeout",
            "30",
            "--format",
            self.format_selector,
            "--merge-output-format",
            "mp4",
            "--remux-video",
            "mp4",
            "--ffmpeg-location",
            self.ffmpeg_path,
            "--max-filesize",
            str(self.max_bytes),
            "--paths",
            str(destination),
            "--output",
            "%(id)s.%(ext)s",
            "--print",
            "after_move:filepath",
            video.url,
        ]
        result = self._run(command)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise CrawlerError("yt-dlp 下载 YouTube 视频失败: " + detail[-1600:])

        output_path: Path | None = None
        for line in reversed((result.stdout or "").splitlines()):
            candidate = Path(line.strip().strip('"'))
            if (
                candidate.is_file()
                and candidate.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov", ".m4v"}
            ):
                output_path = candidate
                break
        if output_path is None:
            candidates = sorted(
                (
                    path
                    for path in destination.glob(f"{video.external_id}.*")
                    if path.is_file()
                    and path.suffix.lower()
                    in {".mp4", ".mkv", ".webm", ".mov", ".m4v"}
                ),
                key=lambda path: path.stat().st_size,
                reverse=True,
            )
            output_path = candidates[0] if candidates else None
        if output_path is None:
            raise CrawlerError("yt-dlp 下载结束但未找到视频文件")
        size = output_path.stat().st_size
        if size <= 0:
            raise CrawlerError("yt-dlp 下载的视频文件为空")
        if size > self.max_bytes:
            output_path.unlink(missing_ok=True)
            raise CrawlerError(
                f"YouTube 视频超过大小限制 ({size} > {self.max_bytes} bytes)"
            )
        self.download_subtitles(video, destination)
        return output_path

    def download_subtitles(self, video: VideoRef, destination: Path) -> None:
        """Best-effort subtitle fetch; missing captions must never fail the video."""

        command = [
            *self._ytdlp_command,
            "--skip-download",
            "--ignore-errors",
            "--no-playlist",
            "--no-warnings",
            "--no-cache-dir",
            "--socket-timeout",
            "30",
            "--retries",
            "1",
            "--write-subs",
            "--write-auto-subs",
            "--sub-langs",
            self.subtitle_languages,
            "--sub-format",
            "srt/vtt/best",
            "--convert-subs",
            "srt",
            "--ffmpeg-location",
            self.ffmpeg_path,
            "--paths",
            str(destination),
            "--output",
            "%(id)s.%(ext)s",
            video.url,
        ]
        try:
            self._run(command)
        except CrawlerError:
            return
