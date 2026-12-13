#!/usr/bin/env python3
"""Import integrated crawler source bundles into an initialized LLM Wiki."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any


REQUIRED_ROOT_PATHS = (
    "AGENTS.md",
    "raw",
    "wiki/index.md",
    "wiki/log.md",
)


def as_text(value: Any) -> str:
    return str(value or "").strip()


def sha256_file(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"JSON 顶层必须是对象: {path}")
    return data


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}-{uuid.uuid4().hex[:8]}.tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def slug_component(value: str, *, fallback: str = "unknown", max_length: int = 64) -> str:
    text = re.sub(r"[^\w\u4e00-\u9fff.-]+", "-", as_text(value), flags=re.UNICODE)
    text = re.sub(r"[-_.]{2,}", "-", text).strip("-._")
    if not text:
        text = fallback
    return text[:max_length].rstrip("-._") or fallback


def short_hash(value: str, length: int = 12) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def parse_date(value: Any, fallback: str | None = None) -> str:
    text = as_text(value)
    if text:
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            pass
    return fallback or date.today().isoformat()


def content_type(metadata: dict[str, Any]) -> str:
    explicit = as_text(metadata.get("content_type"))
    if explicit in {"article", "video", "note"}:
        return explicit
    if isinstance(metadata.get("article"), dict):
        return "article"
    if isinstance(metadata.get("note"), dict):
        return "note"
    if isinstance(metadata.get("video"), dict):
        return "video"
    raise ValueError("metadata.json 缺少可识别的内容类型")


def primary_path_for(kind: str) -> str:
    return {"article": "article.md", "note": "note.md", "video": "video.mp4"}[kind]


def infer_files(bundle_dir: Path, primary_path: str) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    for path in sorted(bundle_dir.rglob("*")):
        if not path.is_file() or path.name in {".DS_Store", "bundle.json"}:
            continue
        relative = path.relative_to(bundle_dir).as_posix()
        if relative == primary_path:
            role = "primary"
        elif path.name == "metadata.json":
            role = "metadata"
        elif path.suffix.lower() in {".srt", ".vtt", ".ass", ".ssa"}:
            role = "transcript"
        elif path.name.lower().startswith("cover"):
            role = "cover"
        elif path.name.lower().startswith("image"):
            role = "image"
        else:
            role = "asset"
        files.append(
            {
                "path": relative,
                "role": role,
                "sha256": sha256_file(path),
                "content_type": mimetypes.guess_type(path.name)[0]
                or "application/octet-stream",
                "size": path.stat().st_size,
            }
        )
    return files


def fallback_manifest(bundle_dir: Path, metadata: dict[str, Any]) -> dict[str, Any]:
    platform = as_text(metadata.get("platform"))
    if not platform:
        raise ValueError("metadata.json 缺少 platform")
    kind = content_type(metadata)
    content = metadata.get(kind)
    if not isinstance(content, dict):
        raise ValueError(f"metadata.json 缺少 {kind} 内容信息")
    external_id = as_text(content.get("external_id"))
    if not external_id:
        raise ValueError("metadata.json 缺少内容 external_id")
    primary_path = primary_path_for(kind)
    primary_file = bundle_dir / primary_path
    if not primary_file.is_file():
        raise ValueError(f"来源缺少主文件: {primary_path}")
    content_hash = sha256_file(primary_file)
    captured_at = as_text(metadata.get("captured_at"))
    try:
        captured = datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
        capture_prefix = captured.strftime("%Y%m%dT%H%M%S")
    except ValueError:
        capture_prefix = datetime.now().strftime("%Y%m%dT%H%M%S")
    source_key = (
        f"{slug_component(platform, max_length=24)}-{kind}-"
        f"{slug_component(external_id, max_length=64)}"
    )
    account = metadata.get("account") if isinstance(metadata.get("account"), dict) else {}
    author = as_text(content.get("author")) or as_text(account.get("name"))
    return {
        "schema_version": 2,
        "bundle_id": f"{capture_prefix}_{content_hash[:8]}",
        "capture_id": f"{capture_prefix}_{content_hash[:8]}",
        "source_key": source_key,
        "platform": platform,
        "content_type": kind,
        "external_id": external_id,
        "canonical_url": as_text(content.get("canonical_url")) or as_text(content.get("url")),
        "title": as_text(content.get("title")) or source_key,
        "author": author,
        "author_id": as_text(content.get("author_id")),
        "publisher": {
            "name": as_text(account.get("name")),
            "external_id": as_text(account.get("external_id")),
            "source_url": as_text(account.get("source_url")),
        },
        "published_at": as_text(content.get("published_at")) or None,
        "captured_at": as_text(metadata.get("captured_at")) or datetime.now().isoformat(),
        "duration_seconds": content.get("duration_seconds"),
        "primary_path": primary_path,
        "content_hash": content_hash,
        "files": infer_files(bundle_dir, primary_path),
        "derived": [],
        "warnings": list(metadata.get("warnings", [])),
    }


def load_bundle(bundle_dir: Path) -> dict[str, Any]:
    manifest_path = bundle_dir / "bundle.json"
    if manifest_path.is_file():
        manifest = read_json(manifest_path)
    else:
        metadata_path = bundle_dir / "metadata.json"
        manifest = fallback_manifest(bundle_dir, read_json(metadata_path))
    for field in ("source_key", "platform", "content_type", "external_id", "title"):
        if not as_text(manifest.get(field)):
            raise ValueError(f"bundle 缺少字段 {field}: {bundle_dir}")
    if not as_text(manifest.get("capture_id")):
        manifest["capture_id"] = as_text(manifest.get("bundle_id")) or uuid.uuid4().hex[:16]
    if not as_text(manifest.get("content_hash")):
        primary = bundle_dir / as_text(manifest.get("primary_path"))
        if not primary.is_file():
            raise ValueError(f"bundle 缺少主文件: {bundle_dir}")
        manifest["content_hash"] = sha256_file(primary)
    return manifest


def validate_root(root: Path) -> Path:
    resolved = root.expanduser().resolve(strict=False)
    missing = [name for name in REQUIRED_ROOT_PATHS if not (resolved / name).exists()]
    if missing:
        raise ValueError(
            f"知识库尚未初始化或结构不完整: {resolved}; 缺少: {', '.join(missing)}"
        )
    return resolved


def destination_dir(root: Path, bundle: dict[str, Any]) -> Path:
    kind = as_text(bundle["content_type"])
    platform = slug_component(as_text(bundle["platform"]), max_length=24)
    source_key = slug_component(as_text(bundle["source_key"]), max_length=80)
    capture_id = slug_component(as_text(bundle["capture_id"]), max_length=100)
    base = root / "raw" / ("videos" if kind == "video" else "articles")
    return base / platform / source_key / capture_id


def derived_dir(root: Path, bundle: dict[str, Any]) -> Path:
    source_key = slug_component(as_text(bundle["source_key"]), max_length=80)
    capture_id = slug_component(as_text(bundle["capture_id"]), max_length=100)
    return root / "raw" / "derived" / source_key / capture_id


def find_existing(root: Path, bundle: dict[str, Any]) -> Path | None:
    kind = as_text(bundle["content_type"])
    platform = slug_component(as_text(bundle["platform"]), max_length=24)
    source_key = slug_component(as_text(bundle["source_key"]), max_length=80)
    base = root / "raw" / ("videos" if kind == "video" else "articles") / platform / source_key
    if not base.is_dir():
        return None
    target_hash = as_text(bundle.get("content_hash"))
    for manifest_path in sorted(base.glob("*/bundle.json")):
        try:
            existing = read_json(manifest_path)
        except (OSError, ValueError):
            continue
        if as_text(existing.get("content_hash")) == target_hash:
            return manifest_path.parent
    return None


def move_tree(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(f"目标目录已存在: {destination}")
    temporary = destination.parent / f".tmp-{destination.name}-{uuid.uuid4().hex[:8]}"
    try:
        shutil.copytree(
            source,
            temporary,
            ignore=shutil.ignore_patterns(".DS_Store", ".tmp-*"),
        )
        os.replace(temporary, destination)
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise


def normalize_timestamp(value: str) -> str:
    value = value.strip().replace(",", ".")
    match = re.match(r"^(\d{1,2}):(\d{2}):(\d{2})", value)
    if match:
        hour, minute, second = (int(part) for part in match.groups())
        return f"{hour:02d}:{minute:02d}:{second:02d}"
    match = re.match(r"^(\d{1,2}):(\d{2})", value)
    if match:
        minute, second = (int(part) for part in match.groups())
        return f"00:{minute:02d}:{second:02d}"
    return value


def _clean_subtitle_line(value: str) -> str:
    value = html.unescape(re.sub(r"<[^>]+>", "", value))
    return value.strip()


def _subtitle_cues_to_markdown(text: str) -> str:
    chunks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip())
    sections: list[str] = []
    for chunk in chunks:
        lines = [line.strip() for line in chunk.splitlines() if line.strip()]
        if len(lines) < 2:
            continue
        timing_index = next(
            (index for index, line in enumerate(lines) if "-->" in line),
            None,
        )
        if timing_index is None:
            continue
        start = lines[timing_index].split("-->", 1)[0]
        content = "\n".join(
            cleaned
            for line in lines[timing_index + 1 :]
            if (cleaned := _clean_subtitle_line(line))
        ).strip()
        if content:
            sections.append(f"## {normalize_timestamp(start)}\n\n{content}")
    return "\n\n".join(sections).strip() + "\n"


def srt_to_markdown(text: str) -> str:
    return _subtitle_cues_to_markdown(text)


def vtt_to_markdown(text: str) -> str:
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n")
    blocks = re.split(r"\n\s*\n", normalized.strip())
    cues: list[str] = []
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        if lines[0].startswith("WEBVTT"):
            lines = lines[1:]
        if not lines or lines[0].startswith(("NOTE", "STYLE", "REGION")):
            continue
        if any("-->" in line for line in lines):
            cues.append("\n".join(lines))
    return _subtitle_cues_to_markdown("\n\n".join(cues))


def resolve_executable(executable: str) -> str | None:
    """Resolve CLI tools even when the agent runtime has a minimal PATH."""

    expanded = os.path.expanduser(as_text(executable))
    if not expanded:
        return None
    if os.path.dirname(expanded):
        path = Path(expanded)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        return None
    found = shutil.which(expanded)
    if found:
        return found
    search_dirs = (
        Path.home() / ".local" / "bin",
        Path.home() / "anaconda3" / "bin",
        Path.home() / "miniconda3" / "bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
    )
    for directory in search_dirs:
        candidate = directory / expanded
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _asr_executable_candidates(requested: str) -> list[str]:
    names = [requested] if as_text(requested) else []
    names.extend(
        [
            "faster-whisper",
            "whisper-ctranslate2",
            "whisper",
            "mlx_whisper",
        ]
    )
    if os.environ.get("LLM_WIKI_WHISPER_CPP_MODEL"):
        names.append("whisper-cli")
    unique: list[str] = []
    seen: set[str] = set()
    for name in names:
        key = os.path.expanduser(name)
        if key not in seen:
            seen.add(key)
            unique.append(name)
    return unique


def _asr_tool_kind(executable: str) -> str:
    name = Path(executable).name.lower()
    if "faster" in name or "ctranslate2" in name:
        return "faster-whisper"
    if "mlx" in name:
        return "mlx-whisper"
    if name in {"whisper", "whisper.exe"}:
        return "openai-whisper"
    if "whisper-cli" in name or "whisper-cpp" in name:
        return "whisper.cpp"
    # Custom wrappers are usually faster-whisper/whisper-ctranslate2 compatible.
    return "faster-whisper"


def _asr_command(
    executable: str,
    video_path: Path,
    output_dir: Path,
    *,
    model: str,
    language: str,
) -> tuple[str, list[str]]:
    kind = _asr_tool_kind(executable)
    if kind == "whisper.cpp":
        model_path = os.path.expanduser(os.environ["LLM_WIKI_WHISPER_CPP_MODEL"])
        return kind, [
            executable,
            "-m",
            model_path,
            "-l",
            language,
            "-osrt",
            "-of",
            str(output_dir / "transcript"),
            str(video_path),
        ]
    if kind == "openai-whisper":
        return kind, [
            executable,
            str(video_path),
            "--model",
            model,
            "--language",
            language,
            "--task",
            "transcribe",
            "--device",
            "cpu",
            "--output_format",
            "srt",
            "--output_dir",
            str(output_dir),
            "--verbose",
            "False",
        ]
    if kind == "mlx-whisper":
        return kind, [
            executable,
            str(video_path),
            "--model",
            model,
            "--language",
            language,
            "--task",
            "transcribe",
            "--output_format",
            "srt",
            "--output_dir",
            str(output_dir),
        ]
    return kind, [
        executable,
        str(video_path),
        "--model",
        model,
        "--language",
        language,
        "--task",
        "transcribe",
        "--device",
        "cpu",
        "--compute_type",
        "int8",
        "--threads",
        "8",
        "--beam_size",
        "1",
        "--vad_filter",
        "True",
        "--output_format",
        "srt",
        "--output_dir",
        str(output_dir),
        "--local_files_only",
        "True",
    ]


def _subtitle_candidates(video_path: Path, language: str) -> list[Path]:
    suffixes = {".srt", ".vtt", ".ass", ".ssa"}
    language_key = language.lower().split("-", 1)[0]
    candidates = [
        path
        for path in video_path.parent.rglob("*")
        if path.is_file() and path.suffix.lower() in suffixes
    ]

    def priority(path: Path) -> tuple[int, int, int, str]:
        lowered = path.name.lower()
        if language_key and language_key in lowered:
            language_rank = 0
        elif "zh" in lowered and language_key in {"zh", "yue"}:
            language_rank = 1
        elif "en" in lowered:
            language_rank = 2
        else:
            language_rank = 3
        suffix_rank = {".srt": 0, ".vtt": 1, ".ass": 2, ".ssa": 3}[path.suffix.lower()]
        stem_rank = 0 if path.stem.startswith(video_path.stem) else 1
        return language_rank, stem_rank, suffix_rank, lowered

    return sorted(candidates, key=priority)


def _subtitle_to_markdown(
    path: Path,
    output_dir: Path,
    *,
    ffmpeg_path: str,
) -> str:
    if path.suffix.lower() in {".ass", ".ssa"}:
        ffmpeg = resolve_executable(ffmpeg_path)
        if ffmpeg is None:
            return ""
        converted = output_dir / f".converted-{uuid.uuid4().hex[:8]}.srt"
        try:
            result = subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(path),
                    str(converted),
                ],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if result.returncode != 0 or not converted.is_file():
                return ""
            return srt_to_markdown(
                converted.read_text(encoding="utf-8", errors="replace")
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        finally:
            converted.unlink(missing_ok=True)
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix.lower() == ".vtt":
        return vtt_to_markdown(text)
    return srt_to_markdown(text)


def _write_transcript_from_subtitle(
    subtitle_path: Path,
    output_dir: Path,
    meta: dict[str, Any],
    *,
    tool: str,
    ffmpeg_path: str,
) -> dict[str, Any] | None:
    markdown = _subtitle_to_markdown(
        subtitle_path,
        output_dir,
        ffmpeg_path=ffmpeg_path,
    )
    if not markdown.strip():
        return None
    srt_path: Path | None = None
    if subtitle_path.suffix.lower() == ".srt":
        srt_path = output_dir / "transcript.srt"
        if subtitle_path.resolve() != srt_path.resolve():
            shutil.copyfile(subtitle_path, srt_path)
    markdown_path = output_dir / "transcript.md"
    markdown_path.write_text(markdown, encoding="utf-8")
    meta.update(
        {
            "tool": tool,
            "status": "success",
            "error": None,
            "srt": "transcript.srt" if srt_path is not None else None,
            "markdown": "transcript.md",
            "subtitle_source": subtitle_path.name,
        }
    )
    write_json(output_dir / "transcript.meta.json", meta)
    return meta


def _extract_embedded_subtitle(
    video_path: Path,
    output_dir: Path,
    *,
    ffmpeg_path: str,
) -> Path | None:
    ffmpeg = resolve_executable(ffmpeg_path)
    if ffmpeg is None:
        return None
    target = output_dir / ".embedded-subtitle.srt"
    target.unlink(missing_ok=True)
    try:
        result = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(video_path),
                "-map",
                "0:s:0?",
                "-c:s",
                "srt",
                str(target),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode == 0 and target.is_file() and target.stat().st_size > 0:
        return target
    target.unlink(missing_ok=True)
    return None


def transcribe_video(
    video_path: Path,
    output_dir: Path,
    *,
    executable: str,
    model: str,
    language: str,
    timeout: float,
    ffmpeg_path: str = "ffmpeg",
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    meta: dict[str, Any] = {
        "tool": None,
        "requested_tool": executable,
        "model": model,
        "language": language,
        "status": "failed",
        "error": None,
        "srt": None,
        "markdown": None,
        "attempts": [],
    }

    for subtitle in _subtitle_candidates(video_path, language):
        if subtitle.name.startswith("."):
            continue
        result = _write_transcript_from_subtitle(
            subtitle,
            output_dir,
            meta,
            tool="sidecar-subtitle",
            ffmpeg_path=ffmpeg_path,
        )
        if result is not None:
            return result

    embedded = _extract_embedded_subtitle(
        video_path,
        output_dir,
        ffmpeg_path=ffmpeg_path,
    )
    if embedded is not None:
        result = _write_transcript_from_subtitle(
            embedded,
            output_dir,
            meta,
            tool="embedded-subtitle",
            ffmpeg_path=ffmpeg_path,
        )
        embedded.unlink(missing_ok=True)
        if result is not None:
            return result

    attempted: list[dict[str, str]] = []
    missing: list[str] = []
    for candidate in _asr_executable_candidates(executable):
        resolved = resolve_executable(candidate)
        if resolved is None:
            missing.append(candidate)
            continue
        attempt_dir = output_dir / f".asr-{uuid.uuid4().hex[:8]}"
        attempt_dir.mkdir(parents=True, exist_ok=True)
        kind, command = _asr_command(
            resolved,
            video_path,
            attempt_dir,
            model=model,
            language=language,
        )
        attempt: dict[str, str] = {
            "tool": kind,
            "executable": resolved,
            "status": "failed",
        }
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            attempt["error"] = "转录超时"
            attempted.append(attempt)
            shutil.rmtree(attempt_dir, ignore_errors=True)
            continue
        except OSError as exc:
            attempt["error"] = f"无法执行: {exc}"
            attempted.append(attempt)
            shutil.rmtree(attempt_dir, ignore_errors=True)
            continue
        candidates = sorted(
            attempt_dir.rglob("*.srt"),
            key=lambda path: path.stat().st_mtime,
        )
        if result.returncode != 0 or not candidates:
            detail = (result.stderr or result.stdout or "").strip()
            attempt["error"] = detail[-2000:] or "未生成 SRT 文件"
            attempted.append(attempt)
            shutil.rmtree(attempt_dir, ignore_errors=True)
            continue

        srt_path = output_dir / "transcript.srt"
        os.replace(candidates[0], srt_path)
        markdown_path = output_dir / "transcript.md"
        markdown_path.write_text(
            srt_to_markdown(srt_path.read_text(encoding="utf-8", errors="replace")),
            encoding="utf-8",
        )
        attempt["status"] = "success"
        attempted.append(attempt)
        meta.update(
            {
                "tool": kind,
                "status": "success",
                "error": None,
                "srt": "transcript.srt",
                "markdown": "transcript.md",
                "attempts": attempted,
            }
        )
        shutil.rmtree(attempt_dir, ignore_errors=True)
        write_json(output_dir / "transcript.meta.json", meta)
        return meta

    meta["attempts"] = attempted
    if attempted:
        meta["error"] = "；".join(
            f"{item['tool']}: {item.get('error', '转录失败')}"
            for item in attempted
        )[-2000:]
    else:
        tools = "、".join(missing) or as_text(executable) or "faster-whisper"
        meta["error"] = (
            f"未找到可用转录工具（尝试：{tools}）；也没有找到可用的视频字幕轨道。"
            "请安装 faster-whisper/whisper，或通过 --faster-whisper/--asr-executable "
            "指定本地命令行工具。"
        )
    write_json(output_dir / "transcript.meta.json", meta)
    return meta


def entity_specs(bundle: dict[str, Any]) -> list[dict[str, str]]:
    platform = as_text(bundle["platform"])
    publisher = bundle.get("publisher") if isinstance(bundle.get("publisher"), dict) else {}
    publisher_name = as_text(publisher.get("name")) or "未知发布者"
    publisher_id = as_text(publisher.get("external_id")) or publisher_name
    author_name = as_text(bundle.get("author")) or publisher_name
    author_id = as_text(bundle.get("author_id")) or author_name
    profile_url = as_text(publisher.get("source_url")) or as_text(bundle.get("canonical_url"))

    if platform == "wechat":
        publisher_key = (
            "wechat-publisher-"
            + short_hash(f"wechat:publisher:{publisher_id}")
        )
        author_key = "wechat-author-" + short_hash(f"wechat:author:{author_id}")
        return [
            {
                "role": "publisher",
                "key": publisher_key,
                "title": f"{publisher_name}（公众号）",
                "name": publisher_name,
                "external_id": publisher_id,
                "profile_url": profile_url,
                "related_key": author_key,
                "related_role": "作者",
            },
            {
                "role": "author",
                "key": author_key,
                "title": f"{author_name}（作者）",
                "name": author_name,
                "external_id": author_id,
                "profile_url": profile_url,
                "related_key": publisher_key,
                "related_role": "公众号发布者",
            },
        ]

    author_key = (
        f"{slug_component(platform, max_length=20)}-author-"
        + short_hash(f"{platform}:author:{author_id}")
    )
    return [
        {
            "role": "author",
            "key": author_key,
            "title": author_name,
            "name": author_name,
            "external_id": author_id,
            "profile_url": profile_url,
            "related_key": "",
            "related_role": "",
        }
    ]


def split_frontmatter(text: str) -> tuple[list[str], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return [], text
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return lines[: index + 1], "\n".join(lines[index + 1 :]).lstrip("\n")
    return [], text


def update_frontmatter(text: str, updates: dict[str, str]) -> str:
    frontmatter, body = split_frontmatter(text)
    if not frontmatter:
        return text
    closing = len(frontmatter) - 1
    lines = frontmatter[:-1]
    for key, value in updates.items():
        replacement = f"{key}: {value}"
        found = False
        for index, line in enumerate(lines):
            if line.startswith(f"{key}:"):
                lines[index] = replacement
                found = True
                break
        if not found:
            lines.append(replacement)
    return "\n".join([*lines, "---", "", body.rstrip()]) + "\n"


def source_sources_value(source_key: str) -> str:
    return json.dumps([f"sources/{source_key}"], ensure_ascii=False)


def render_entity_page(
    root: Path,
    entity: dict[str, str],
    source_key: str,
    source_title: str,
    platform: str,
    today: str,
) -> str:
    related = ""
    if entity.get("related_key"):
        related = (
            f"- {entity['related_role']}：[[entities/{entity['related_key']}|"
            f"{entity['related_role']}实体]]\n"
        )
    return (
        "---\n"
        f'title: "{entity["title"].replace(chr(34), chr(39))}"\n'
        "type: entity\n"
        "status: active\n"
        f'created: "{today}"\n'
        f'updated: "{today}"\n'
        f"tags: [entity, {entity['role']}]\n"
        "aliases: []\n"
        f"sources: {source_sources_value(source_key)}\n"
        "confidence: medium\n"
        f"entity_type: {entity['role']}\n"
        f"platform: {platform}\n"
        f'external_id: "{entity["external_id"]}"\n'
        f'profile_url: "{entity["profile_url"]}"\n'
        "---\n\n"
        f"# {entity['title']}\n\n"
        "## 概述\n\n"
        f"- 平台：{platform}\n"
        f"- 角色：{entity['role']}\n"
        f"- 名称：{entity['name']}\n\n"
        "## 已收录来源\n\n"
        f"- [[sources/{source_key}|{source_title}]]\n\n"
        "## 相关实体\n\n"
        f"{related or '- 暂无。'}\n\n"
        "## 开放问题\n\n"
        "- 如作者或发布者身份发生变化，需要人工确认后再合并实体。\n"
    )


def upsert_entity_page(
    root: Path,
    entity: dict[str, str],
    *,
    source_key: str,
    source_title: str,
    platform: str,
    today: str,
) -> Path:
    path = root / "wiki" / "entities" / f"{entity['key']}.md"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            render_entity_page(root, entity, source_key, source_title, platform, today),
            encoding="utf-8",
        )
        return path

    text = path.read_text(encoding="utf-8")
    sources_line_match = re.search(r"^sources:\s*(.*)$", text, flags=re.MULTILINE)
    source_values: list[str] = []
    if sources_line_match:
        source_values = re.findall(r'"([^"]+)"', sources_line_match.group(1))
    target_source = f"sources/{source_key}"
    if target_source not in source_values:
        source_values.append(target_source)
    text = update_frontmatter(
        text,
        {
            "updated": json.dumps(today, ensure_ascii=False),
            "sources": json.dumps(source_values, ensure_ascii=False),
        },
    )
    source_link = f"[[sources/{source_key}|{source_title}]]"
    if source_link not in text:
        marker = "## 已收录来源"
        if marker in text:
            text = text.replace(marker, f"{marker}\n\n- {source_link}", 1)
        else:
            text = text.rstrip() + f"\n\n## 已收录来源\n\n- {source_link}\n"
    if entity.get("related_key"):
        related_link = f"[[entities/{entity['related_key']}|"
        if related_link not in text:
            marker = "## 相关实体"
            link = f"[[entities/{entity['related_key']}|{entity['related_role']}实体]]"
            if marker in text:
                text = text.replace(marker, f"{marker}\n\n- {link}", 1)
            else:
                text = text.rstrip() + f"\n\n## 相关实体\n\n- {link}\n"
    path.write_text(text, encoding="utf-8")
    return path


def render_source_page(
    bundle: dict[str, Any],
    *,
    source_path: str,
    derived_path: str | None,
    transcript_status: str,
    transcript_tool: str | None,
    publisher_key: str,
    author_key: str,
    confidence: str,
    today: str,
) -> str:
    title = as_text(bundle["title"]).replace('"', "'")
    published = parse_date(bundle.get("published_at"), today)
    publisher = bundle.get("publisher") if isinstance(bundle.get("publisher"), dict) else {}
    lines = [
        "---",
        f'title: "{title}"',
        "type: source",
        "status: active",
        f'created: "{today}"',
        f'updated: "{today}"',
        f"tags: [source, {bundle['content_type']}]",
        "aliases: []",
        "sources: []",
        f'source_path: "{source_path}"',
    ]
    if derived_path:
        lines.append(f'derived_path: "{derived_path}"')
    lines.extend(
        [
            f"source_type: {bundle['content_type']}",
            f'source_url: "{as_text(bundle.get("canonical_url"))}"',
            f'published: "{published}"',
            f'retrieved: "{today}"',
            f'captured_at: "{as_text(bundle.get("captured_at"))}"',
            f"platform: {bundle['platform']}",
            f'external_id: "{bundle["external_id"]}"',
            f'content_hash: "{bundle["content_hash"]}"',
            f"transcript_status: {transcript_status}",
            f"transcript_tool: {transcript_tool or 'none'}",
            "compile_status: pending",
            f"publisher_entity: entities/{publisher_key}",
            f"author_entity: entities/{author_key}",
            f"confidence: {confidence}",
            "---",
            "",
            f"# {bundle['title']}",
            "",
            "## 摘要",
            "",
            "来源页已自动入库，等待 LLM 完成摘要、关键主张和引用定位。",
            "",
            "## 元数据",
            "",
            f"- 平台：{bundle['platform']}",
            f"- 类型：{bundle['content_type']}",
            f"- 作者：{as_text(bundle.get('author')) or '未知'}",
            f"- 发布者：{as_text(publisher.get('name')) or '未知'}",
            f"- 发布时间：{published}",
            f"- 原始链接：{as_text(bundle.get('canonical_url'))}",
            "",
            "## 关系",
            "",
            f"- 发布者：[[entities/{publisher_key}|发布者实体]]",
            f"- 作者：[[entities/{author_key}|作者实体]]",
            "",
            "## 提取与定位",
            "",
            f"- 原始文件：`{source_path}`",
        ]
    )
    if derived_path:
        lines.append(f"- 派生文本：`{derived_path}`")
    lines.extend(
        [
            f"- 转录状态：{transcript_status}",
            "",
            "## 待办",
            "",
            "- [ ] 完成来源摘要与核心主张。",
            "- [ ] 为关键事实补充章节或时间戳定位。",
            "- [ ] 检查与现有概念、主题页面的关系。",
            "",
        ]
    )
    return "\n".join(lines)


def source_page_path(root: Path, source_key: str) -> Path:
    return root / "wiki" / "sources" / f"{source_key}.md"


def upsert_source_page(
    root: Path,
    bundle: dict[str, Any],
    *,
    source_path: str,
    derived_path: str | None,
    transcript_status: str,
    transcript_tool: str | None,
    publisher_key: str,
    author_key: str,
    confidence: str,
    today: str,
    compile_pending: bool = True,
) -> Path:
    path = source_page_path(root, as_text(bundle["source_key"]))
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            render_source_page(
                bundle,
                source_path=source_path,
                derived_path=derived_path,
                transcript_status=transcript_status,
                transcript_tool=transcript_tool,
                publisher_key=publisher_key,
                author_key=author_key,
                confidence=confidence,
                today=today,
            ),
            encoding="utf-8",
        )
        return path

    text = path.read_text(encoding="utf-8")
    updates = {
        "title": json.dumps(as_text(bundle["title"]), ensure_ascii=False),
        "updated": json.dumps(today, ensure_ascii=False),
        "source_path": json.dumps(source_path, ensure_ascii=False),
        "source_url": json.dumps(as_text(bundle.get("canonical_url")), ensure_ascii=False),
        "published": json.dumps(parse_date(bundle.get("published_at"), today), ensure_ascii=False),
        "captured_at": json.dumps(as_text(bundle.get("captured_at")), ensure_ascii=False),
        "content_hash": json.dumps(as_text(bundle.get("content_hash")), ensure_ascii=False),
        "transcript_status": transcript_status,
        "transcript_tool": transcript_tool or "none",
        "publisher_entity": f"entities/{publisher_key}",
        "author_entity": f"entities/{author_key}",
        "confidence": confidence,
    }
    if compile_pending:
        updates["compile_status"] = "pending"
    if derived_path:
        updates["derived_path"] = json.dumps(derived_path, ensure_ascii=False)
    text = update_frontmatter(text, updates)
    capture_id = as_text(bundle["capture_id"])
    if capture_id not in text:
        if "## 版本记录" not in text:
            text = text.rstrip() + "\n\n## 版本记录\n"
        text = text.rstrip() + (
            f"\n- {as_text(bundle.get('captured_at'))}：`{source_path}` "
            f"({capture_id})\n"
        )
    path.write_text(text, encoding="utf-8")
    return path


def ensure_index_entry(
    index_path: Path,
    *,
    section: str,
    target: str,
    label: str,
    description: str,
) -> None:
    text = index_path.read_text(encoding="utf-8")
    if f"[[{target}" in text:
        return
    entry = f"- [[{target}|{label}]] — {description}"
    lines = text.splitlines()
    heading = f"## {section}"
    try:
        start = lines.index(heading)
    except ValueError:
        text = text.rstrip() + f"\n\n{heading}\n\n{entry}\n"
        index_path.write_text(text, encoding="utf-8")
        return
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("## "):
            end = index
            break
    segment = [
        line
        for line in lines[start + 1 : end]
        if not line.strip().startswith("_尚未")
    ]
    while segment and not segment[-1].strip():
        segment.pop()
    segment.extend(["", entry, ""])
    lines = lines[: start + 1] + segment + lines[end:]
    index_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def append_log(root: Path, bundle: dict[str, Any], *, transcript_status: str, today: str) -> None:
    log_path = root / "wiki" / "log.md"
    text = log_path.read_text(encoding="utf-8").rstrip()
    entry = (
        f"\n\n## [{today}] import | {bundle['title']}\n\n"
        f"- 新增：`sources/{bundle['source_key']}`\n"
        f"- 原始资料：`{destination_dir(root, bundle).relative_to(root).as_posix()}`\n"
        f"- 转录：{transcript_status}\n"
        "- 状态：等待 LLM 编译来源摘要\n"
    )
    log_path.write_text(text + entry, encoding="utf-8")


def write_compile_queue(
    root: Path,
    bundle: dict[str, Any],
    *,
    source_page: Path,
    source_path: Path,
    derived_path: Path | None,
    publisher_key: str,
    author_key: str,
    transcript_status: str,
    transcript_tool: str | None = None,
) -> Path:
    queue_dir = root / ".compile-queue"
    queue_dir.mkdir(parents=True, exist_ok=True)
    queue_path = queue_dir / f"{bundle['source_key']}-{bundle['capture_id']}.json"
    write_json(
        queue_path,
        {
            "schema_version": 1,
            "status": "pending",
            "created_at": datetime.now().astimezone().isoformat(),
            "source_key": bundle["source_key"],
            "source_page": source_page.relative_to(root).as_posix(),
            "source_path": source_path.relative_to(root).as_posix(),
            "derived_path": derived_path.relative_to(root).as_posix() if derived_path else None,
            "platform": bundle["platform"],
            "content_type": bundle["content_type"],
            "external_id": bundle["external_id"],
            "title": bundle["title"],
            "transcript_status": transcript_status,
            "transcript_tool": transcript_tool or "none",
            "publisher_entity": f"entities/{publisher_key}",
            "author_entity": f"entities/{author_key}",
            "warnings": bundle.get("warnings", []),
        },
    )
    return queue_path


def import_one(
    root: Path,
    bundle_dir: Path,
    *,
    move: bool,
    no_transcribe: bool,
    asr_executable: str,
    asr_model: str,
    asr_language: str,
    asr_timeout: float,
) -> dict[str, Any]:
    bundle = load_bundle(bundle_dir)
    source_key = as_text(bundle["source_key"])
    existing = find_existing(root, bundle)
    today = date.today().isoformat()
    if existing is not None:
        source_page_existed = source_page_path(root, source_key).is_file()
        existing_manifest: dict[str, Any] = {}
        try:
            existing_manifest = read_json(existing / "bundle.json")
        except (OSError, ValueError):
            pass
        source_path = existing / as_text(bundle.get("primary_path"))
        output_dir = derived_dir(root, bundle)
        transcript_meta_path = output_dir / "transcript.meta.json"
        transcript_meta: dict[str, Any] = {}
        if transcript_meta_path.is_file():
            try:
                transcript_meta = read_json(transcript_meta_path)
            except (OSError, ValueError):
                transcript_meta = {}
            transcript_status = as_text(transcript_meta.get("status")) or "failed"
        elif as_text(bundle["content_type"]) == "video" and no_transcribe:
            transcript_status = "skipped"
        elif as_text(bundle["content_type"]) == "video":
            transcript_status = "failed"
        else:
            transcript_status = "not_applicable"
        retried_transcription = False
        if (
            as_text(bundle["content_type"]) == "video"
            and transcript_status != "success"
            and not no_transcribe
        ):
            transcript_meta = transcribe_video(
                source_path,
                output_dir,
                executable=asr_executable,
                model=asr_model,
                language=asr_language,
                timeout=asr_timeout,
                ffmpeg_path="ffmpeg",
            )
            transcript_status = as_text(transcript_meta.get("status")) or "failed"
            retried_transcription = transcript_status == "success"
        transcript_tool = as_text(transcript_meta.get("tool")) or None
        transcript_markdown = output_dir / "transcript.md"
        derived_path = (
            transcript_markdown
            if transcript_status == "success" and transcript_markdown.is_file()
            else None
        )
        entities = entity_specs(bundle)
        for entity in entities:
            upsert_entity_page(
                root,
                entity,
                source_key=source_key,
                source_title=as_text(bundle["title"]),
                platform=as_text(bundle["platform"]),
                today=today,
            )
        publisher_key = next(
            (item["key"] for item in entities if item["role"] == "publisher"),
            entities[0]["key"],
        )
        author_key = next(
            (item["key"] for item in entities if item["role"] == "author"),
            entities[0]["key"],
        )
        metadata_changed = any(
            as_text(existing_manifest.get(field)) != as_text(bundle.get(field))
            for field in ("title", "author", "canonical_url", "published_at")
        )
        needs_compile = (
            metadata_changed
            or not source_page_existed
            or retried_transcription
        )
        source_page = upsert_source_page(
            root,
            bundle,
            source_path=source_path.relative_to(root).as_posix(),
            derived_path=derived_path.relative_to(root).as_posix() if derived_path else None,
            transcript_status=transcript_status,
            transcript_tool=transcript_tool,
            publisher_key=publisher_key,
            author_key=author_key,
            confidence="low" if transcript_status == "failed" else "medium",
            today=today,
            compile_pending=needs_compile,
        )
        if needs_compile:
            write_compile_queue(
                root,
                bundle,
                source_page=source_page,
                source_path=source_path,
                derived_path=derived_path,
                publisher_key=publisher_key,
                author_key=author_key,
                transcript_status=transcript_status,
                transcript_tool=transcript_tool,
            )
        if move:
            shutil.rmtree(bundle_dir, ignore_errors=True)
        return {
            "status": "skipped",
            "source_key": source_key,
            "path": existing.relative_to(root).as_posix(),
            "reason": "相同内容哈希已存在",
        }

    destination = destination_dir(root, bundle)
    move_tree(bundle_dir, destination)
    write_json(destination / "bundle.json", bundle)
    if move:
        shutil.rmtree(bundle_dir, ignore_errors=True)

    source_path = destination / as_text(bundle.get("primary_path"))
    transcript_meta: dict[str, Any] = {}
    transcript_tool: str | None = None
    derived_path: Path | None = None
    if as_text(bundle["content_type"]) == "video" and not no_transcribe:
        output_dir = derived_dir(root, bundle)
        transcript_meta = transcribe_video(
            source_path,
            output_dir,
            executable=asr_executable,
            model=asr_model,
            language=asr_language,
            timeout=asr_timeout,
            ffmpeg_path="ffmpeg",
        )
        transcript_status = as_text(transcript_meta.get("status")) or "failed"
        transcript_tool = as_text(transcript_meta.get("tool")) or None
        if transcript_status == "success":
            derived_path = output_dir / "transcript.md"
    elif as_text(bundle["content_type"]) == "video":
        transcript_status = "skipped"
    else:
        transcript_status = "not_applicable"

    entities = entity_specs(bundle)
    for entity in entities:
        upsert_entity_page(
            root,
            entity,
            source_key=source_key,
            source_title=as_text(bundle["title"]),
            platform=as_text(bundle["platform"]),
            today=today,
        )
    publisher_key = next((item["key"] for item in entities if item["role"] == "publisher"), entities[0]["key"])
    author_key = next((item["key"] for item in entities if item["role"] == "author"), entities[0]["key"])

    confidence = "low" if transcript_status == "failed" else "medium"
    source_page = upsert_source_page(
        root,
        bundle,
        source_path=source_path.relative_to(root).as_posix(),
        derived_path=derived_path.relative_to(root).as_posix() if derived_path else None,
        transcript_status=transcript_status,
        transcript_tool=transcript_tool,
        publisher_key=publisher_key,
        author_key=author_key,
        confidence=confidence,
        today=today,
    )
    ensure_index_entry(
        root / "wiki" / "index.md",
        section="来源",
        target=f"sources/{source_key}",
        label=as_text(bundle["title"]),
        description=f"{bundle['platform']} {bundle['content_type']} 来源。",
    )
    for entity in entities:
        ensure_index_entry(
            root / "wiki" / "index.md",
            section="实体",
            target=f"entities/{entity['key']}",
            label=entity["title"],
            description=f"{bundle['platform']} {entity['role']}实体。",
        )
    queue_path = write_compile_queue(
        root,
        bundle,
        source_page=source_page,
        source_path=source_path,
        derived_path=derived_path,
        publisher_key=publisher_key,
        author_key=author_key,
        transcript_status=transcript_status,
        transcript_tool=transcript_tool,
    )
    append_log(root, bundle, transcript_status=transcript_status, today=today)
    return {
        "status": "imported",
        "source_key": source_key,
        "path": destination.relative_to(root).as_posix(),
        "source_page": source_page.relative_to(root).as_posix(),
        "derived_path": derived_path.relative_to(root).as_posix() if derived_path else None,
        "transcript_status": transcript_status,
        "transcript_tool": transcript_tool,
        "transcript_error": as_text(transcript_meta.get("error")) or None,
        "queue": queue_path.relative_to(root).as_posix(),
        "publisher_entity": f"entities/{publisher_key}",
        "author_entity": f"entities/{author_key}",
    }


def discover_bundle_dirs(bundle_root: Path) -> list[Path]:
    candidates: set[Path] = set()
    if not bundle_root.exists():
        return []
    for name in ("bundle.json", "metadata.json"):
        for path in bundle_root.rglob(name):
            candidates.add(path.parent)
    return sorted(candidates)


def import_bundles(
    root: Path,
    bundle_root: Path,
    *,
    move: bool = False,
    no_transcribe: bool = False,
    asr_executable: str = "faster-whisper",
    asr_model: str = "base",
    asr_language: str = "zh",
    asr_timeout: float = 3600.0,
) -> tuple[dict[str, Any], int]:
    """Import all bundles below ``bundle_root`` and return report plus exit code."""

    root = validate_root(root)
    bundle_root = bundle_root.expanduser().resolve(strict=False)
    results: list[dict[str, Any]] = []
    exit_code = 0
    for bundle_dir in discover_bundle_dirs(bundle_root):
        try:
            result = import_one(
                root,
                bundle_dir,
                move=move,
                no_transcribe=no_transcribe,
                asr_executable=asr_executable,
                asr_model=asr_model,
                asr_language=asr_language,
                asr_timeout=asr_timeout,
            )
        except Exception as exc:
            exit_code = 1
            result = {
                "status": "failed",
                "bundle": bundle_dir.relative_to(bundle_root).as_posix()
                if bundle_dir.is_relative_to(bundle_root)
                else str(bundle_dir),
                "error": str(exc),
            }
        results.append(result)

    report = {
        "root": str(root),
        "bundle_root": str(bundle_root),
        "imported": sum(item["status"] == "imported" for item in results),
        "skipped": sum(item["status"] == "skipped" for item in results),
        "failed": sum(item["status"] == "failed" for item in results),
        "results": results,
    }
    return report, exit_code


def main() -> int:
    parser = argparse.ArgumentParser(description="Import crawler bundles into an LLM Wiki")
    parser.add_argument("--root", required=True, type=Path, help="Initialized Wiki root")
    parser.add_argument("--bundle-root", required=True, type=Path, help="Directory containing bundles")
    parser.add_argument("--move", action="store_true", help="Remove bundle directories after import")
    parser.add_argument("--no-transcribe", action="store_true", help="Skip video transcription")
    parser.add_argument(
        "--faster-whisper",
        "--asr-executable",
        dest="asr_executable",
        default="faster-whisper",
        help="ASR executable; defaults to faster-whisper with automatic tool fallback",
    )
    parser.add_argument("--asr-model", default="base", help="ASR model, default base")
    parser.add_argument("--asr-language", default="zh", help="ASR language, default zh")
    parser.add_argument("--asr-timeout", type=float, default=3600.0, help="ASR timeout seconds")
    parser.add_argument("--json", action="store_true", help="Emit a JSON import report")
    args = parser.parse_args()

    try:
        report, exit_code = import_bundles(
            args.root,
            args.bundle_root,
            move=args.move,
            no_transcribe=args.no_transcribe,
            asr_executable=args.asr_executable,
            asr_model=args.asr_model,
            asr_language=args.asr_language,
            asr_timeout=args.asr_timeout,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in results:
            print(f"[{item['status']}] {item.get('source_key') or item.get('bundle')}")
            if item.get("source_page"):
                print(f"  来源页: {item['source_page']}")
            if item.get("queue"):
                print(f"  编译队列: {item['queue']}")
            if item.get("error"):
                print(f"  错误: {item['error']}")
            if item.get("transcript_error"):
                print(f"  转录告警: {item['transcript_error']}")
        print(
            f"汇总: imported={report['imported']}, skipped={report['skipped']}, "
            f"failed={report['failed']}"
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
