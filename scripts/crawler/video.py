"""FFmpeg-backed video inspection and MP4 conversion."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import CrawlerError


@dataclass(frozen=True)
class VideoProbe:
    streams: tuple[dict[str, Any], ...]

    @property
    def has_video(self) -> bool:
        return any(stream.get("codec_type") == "video" for stream in self.streams)

    @property
    def has_audio(self) -> bool:
        return any(stream.get("codec_type") == "audio" for stream in self.streams)


class FFmpegConverter:
    """Remux downloaded media into a fast-start MP4, transcoding only as fallback."""

    def __init__(
        self,
        *,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        timeout: float = 300.0,
    ) -> None:
        self.ffmpeg_path = ffmpeg_path
        self.ffprobe_path = ffprobe_path
        self.timeout = timeout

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
            raise CrawlerError(f"未找到媒体处理程序: {command[0]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise CrawlerError(f"媒体处理超时: {command[0]}") from exc
        except OSError as exc:
            raise CrawlerError(f"无法执行媒体处理程序 {command[0]}: {exc}") from exc

    def probe(self, path: Path) -> VideoProbe:
        result = self._run(
            [
                self.ffprobe_path,
                "-v",
                "error",
                "-show_entries",
                "stream=index,codec_type,codec_name,width,height,duration",
                "-of",
                "json",
                str(path),
            ]
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise CrawlerError(f"ffprobe 无法识别下载文件: {detail}")
        try:
            payload = json.loads(result.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise CrawlerError("ffprobe 返回了无效 JSON") from exc
        streams = payload.get("streams", [])
        if not isinstance(streams, list):
            streams = []
        return VideoProbe(
            streams=tuple(item for item in streams if isinstance(item, dict))
        )

    def to_mp4(self, source: Path, target: Path) -> VideoProbe:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.unlink(missing_ok=True)
        copy_command = [
            self.ffmpeg_path,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-map_metadata",
            "0",
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            "-f",
            "mp4",
            str(target),
        ]
        result = self._run(copy_command)
        if result.returncode != 0:
            target.unlink(missing_ok=True)
            transcode_command = [
                self.ffmpeg_path,
                "-y",
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(source),
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "20",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                "-f",
                "mp4",
                str(target),
            ]
            result = self._run(transcode_command)
        if result.returncode != 0:
            target.unlink(missing_ok=True)
            detail = (result.stderr or result.stdout or "").strip()
            raise CrawlerError(f"ffmpeg 转 MP4 失败: {detail}")
        probe = self.probe(target)
        if not probe.has_video:
            target.unlink(missing_ok=True)
            raise CrawlerError("ffmpeg 输出中没有视频流")
        return probe
