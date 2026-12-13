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
from dataclasses import asdict, dataclass, is_dataclass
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


def optional_iso_date(value: Any) -> str | None:
    """Return a frontmatter-safe ISO date, or None when it is not reliable."""

    text = as_text(value)
    if not text:
        return None
    match = re.search(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", text)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return None
    pdf_match = re.search(r"D:(\d{4})(\d{2})(\d{2})", text)
    if pdf_match:
        year, month, day = (int(part) for part in pdf_match.groups())
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def content_type(metadata: dict[str, Any]) -> str:
    explicit = as_text(metadata.get("content_type"))
    if explicit in {"article", "video", "note", "pdf"}:
        return explicit
    if isinstance(metadata.get("article"), dict):
        return "article"
    if isinstance(metadata.get("note"), dict):
        return "note"
    if isinstance(metadata.get("video"), dict):
        return "video"
    if isinstance(metadata.get("pdf"), dict):
        return "pdf"
    raise ValueError("metadata.json 缺少可识别的内容类型")


def primary_path_for(kind: str) -> str:
    return {
        "article": "article.md",
        "note": "note.md",
        "video": "video.mp4",
        "pdf": "document.pdf",
    }[kind]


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
    identity_length = 16 if kind == "pdf" else 64
    source_key = (
        f"{slug_component(platform, max_length=24)}-{kind}-"
        f"{slug_component(external_id, max_length=identity_length)}"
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
        "source_type": as_text(metadata.get("source_type"))
        or as_text(content.get("source_type"))
        or None,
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
    capture_id = slug_component(as_text(bundle["capture_id"]), max_length=100)
    return source_base_dir(root, bundle) / capture_id


def source_base_dir(root: Path, bundle: dict[str, Any]) -> Path:
    """Return the shared raw source base for a bundle content type."""

    kind = as_text(bundle["content_type"])
    source_key = slug_component(as_text(bundle["source_key"]), max_length=80)
    if kind == "pdf":
        return root / "raw" / "documents" / "pdf" / source_key
    platform = slug_component(as_text(bundle["platform"]), max_length=24)
    category = "videos" if kind == "video" else "articles"
    return root / "raw" / category / platform / source_key


def derived_dir(root: Path, bundle: dict[str, Any]) -> Path:
    source_key = slug_component(as_text(bundle["source_key"]), max_length=80)
    capture_id = slug_component(as_text(bundle["capture_id"]), max_length=100)
    return root / "raw" / "derived" / source_key / capture_id


def find_existing(root: Path, bundle: dict[str, Any]) -> Path | None:
    base = source_base_dir(root, bundle)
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


@dataclass
class SourceProcessingOutcome:
    """Normalized result of the content-type-specific processing step."""

    kind: str
    derived_path: Path | None = None
    transcript_status: str = "not_applicable"
    transcript_tool: str | None = None
    transcript_error: str | None = None
    retried: bool = False
    already_extracted: bool = False
    extraction_status: str | None = None
    structure_status: str | None = None
    extraction_backend: str | None = None
    backend_version: str | None = None
    pdf_page_count: int | None = None
    text_page_count: int | None = None
    chapter_count: int | None = None
    table_count: int | None = None
    figure_caption_count: int | None = None
    printed_page_labels: bool | None = None
    outline_source: str | None = None
    warnings: list[str] | None = None
    error: str | None = None
    attempts: list[Any] | None = None
    extraction_dir: Path | None = None
    manifest_path: Path | None = None
    structure_path: Path | None = None


def _result_field(result: Any, name: str, default: Any = None) -> Any:
    if isinstance(result, dict):
        return result.get(name, default)
    return getattr(result, name, default)


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value is not None and value != "" else None
    except (TypeError, ValueError):
        return None


def _bool_or_none(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    text = as_text(value).lower()
    if text in {"true", "yes", "1"}:
        return True
    if text in {"false", "no", "0"}:
        return False
    return None


def _json_safe(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _warning_list(*values: Any) -> list[str]:
    warnings: list[str] = []
    for value in values:
        if not isinstance(value, (list, tuple)):
            continue
        for item in value:
            text = as_text(item)
            if text and text not in warnings:
                warnings.append(text)
    return warnings


def _resolve_output_path(value: Any, *bases: Path) -> Path | None:
    if isinstance(value, Path):
        path = value.expanduser()
    else:
        text = as_text(value)
        if not text:
            return None
        path = Path(text).expanduser()
    if path.is_absolute():
        return path
    for base in bases:
        candidate = base / path
        if candidate.exists():
            return candidate
    return bases[0] / path if bases else path


def _relative_to_root(root: Path, path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return None


def _pdf_outcome_from_data(
    manifest: dict[str, Any],
    latest: dict[str, Any],
    *,
    extraction_dir: Path | None,
    manifest_path: Path | None,
    derived_path: Path | None,
) -> SourceProcessingOutcome:
    status = (
        as_text(manifest.get("extraction_status"))
        or as_text(manifest.get("status"))
        or as_text(latest.get("extraction_status"))
        or as_text(latest.get("pdf_status"))
    )
    warnings = _warning_list(manifest.get("warnings"), latest.get("warnings"))
    error = as_text(manifest.get("error")) or as_text(latest.get("error")) or None
    structure_candidate = (
        extraction_dir / "structure.json" if extraction_dir is not None else None
    )
    structure_path = (
        structure_candidate
        if structure_candidate is not None and structure_candidate.is_file()
        else None
    )
    return SourceProcessingOutcome(
        kind="pdf",
        derived_path=derived_path,
        already_extracted=status in {
            "success",
            "partial",
            "no_text_layer",
            "encrypted",
        },
        extraction_status=status or None,
        structure_status=as_text(manifest.get("structure_status"))
        or as_text(latest.get("structure_status"))
        or None,
        extraction_backend=as_text(manifest.get("backend_used"))
        or as_text(manifest.get("backend"))
        or as_text(latest.get("backend_used"))
        or as_text(latest.get("backend"))
        or as_text(latest.get("extraction_backend"))
        or None,
        backend_version=as_text(manifest.get("backend_version")) or None,
        pdf_page_count=_int_or_none(
            manifest.get("page_count", latest.get("pdf_page_count"))
        ),
        text_page_count=_int_or_none(manifest.get("text_page_count")),
        chapter_count=_int_or_none(
            manifest.get("chapter_count", latest.get("chapter_count"))
        ),
        table_count=_int_or_none(manifest.get("table_count", latest.get("table_count"))),
        figure_caption_count=_int_or_none(manifest.get("figure_caption_count")),
        printed_page_labels=_bool_or_none(
            manifest.get("printed_page_labels", latest.get("printed_page_labels"))
        ),
        outline_source=as_text(manifest.get("outline_source"))
        or as_text(latest.get("outline_source"))
        or None,
        warnings=warnings,
        error=error,
        attempts=_json_safe(manifest.get("attempts") or latest.get("attempts") or []),
        extraction_dir=extraction_dir,
        manifest_path=manifest_path,
        structure_path=structure_path,
    )


def inspect_pdf_extraction(output_root: Path) -> SourceProcessingOutcome | None:
    """Read the latest extraction record without importing the PDF package."""

    latest_path = output_root / "latest.json"
    if latest_path.is_file():
        try:
            latest = read_json(latest_path)
        except (OSError, ValueError):
            latest = {}
        extraction_dir = _resolve_output_path(
            latest.get("extraction_path"),
            output_root,
        )
        manifest_path = _resolve_output_path(
            latest.get("manifest_path"),
            output_root,
            extraction_dir or output_root,
        )
        if manifest_path is None and extraction_dir is not None:
            manifest_path = extraction_dir / "manifest.json"
        manifest: dict[str, Any] = {}
        if manifest_path is not None and manifest_path.is_file():
            try:
                manifest = read_json(manifest_path)
            except (OSError, ValueError):
                manifest = {}
        content_path = _resolve_output_path(latest.get("content_path"), output_root)
        if (
            content_path is None
            and extraction_dir is not None
            and (extraction_dir / "content.md").is_file()
        ):
            content_path = extraction_dir / "content.md"
        if manifest or latest:
            return _pdf_outcome_from_data(
                manifest,
                latest,
                extraction_dir=extraction_dir,
                manifest_path=manifest_path,
                derived_path=content_path,
            )

    manifests = sorted(
        output_root.glob("extractions/*/manifest.json"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for manifest_path in manifests:
        try:
            manifest = read_json(manifest_path)
        except (OSError, ValueError):
            continue
        extraction_dir = manifest_path.parent
        content_path = extraction_dir / "content.md"
        return _pdf_outcome_from_data(
            manifest,
            {},
            extraction_dir=extraction_dir,
            manifest_path=manifest_path,
            derived_path=content_path if content_path.is_file() else None,
        )
    return None


def _pdf_outcome_from_result(result: Any, output_root: Path) -> SourceProcessingOutcome:
    extraction_dir = _resolve_output_path(
        _result_field(result, "extraction_dir"),
        output_root,
    )
    manifest_path = _resolve_output_path(
        _result_field(result, "manifest_path"),
        output_root,
        extraction_dir or output_root,
    )
    derived_path = _resolve_output_path(
        _result_field(result, "derived_path") or _result_field(result, "content_path"),
        output_root,
        extraction_dir or output_root,
    )
    if (
        derived_path is None
        and extraction_dir is not None
        and (extraction_dir / "content.md").is_file()
    ):
        derived_path = extraction_dir / "content.md"
    structure_path = _resolve_output_path(
        _result_field(result, "structure_path"),
        output_root,
        extraction_dir or output_root,
    )
    if (
        structure_path is None
        and extraction_dir is not None
        and (extraction_dir / "structure.json").is_file()
    ):
        structure_path = extraction_dir / "structure.json"
    status = as_text(_result_field(result, "status")) or "failed"
    warnings = _warning_list(_result_field(result, "warnings", []))
    return SourceProcessingOutcome(
        kind="pdf",
        derived_path=derived_path,
        extraction_status=status,
        structure_status=as_text(_result_field(result, "structure_status")) or None,
        extraction_backend=as_text(_result_field(result, "backend")) or None,
        backend_version=as_text(_result_field(result, "backend_version")) or None,
        pdf_page_count=_int_or_none(_result_field(result, "page_count")),
        text_page_count=_int_or_none(_result_field(result, "text_page_count")),
        chapter_count=_int_or_none(_result_field(result, "chapter_count")),
        table_count=_int_or_none(_result_field(result, "table_count")),
        figure_caption_count=_int_or_none(
            _result_field(result, "figure_caption_count")
        ),
        printed_page_labels=_bool_or_none(
            _result_field(result, "printed_page_labels")
        ),
        outline_source=as_text(_result_field(result, "outline_source")) or None,
        warnings=warnings,
        error=as_text(_result_field(result, "error")) or None,
        attempts=_json_safe(_result_field(result, "attempts", []) or []),
        extraction_dir=extraction_dir,
        manifest_path=manifest_path,
        structure_path=structure_path,
    )


def _process_pdf(
    source_path: Path,
    output_root: Path,
    *,
    pdf_backend: str,
    pdf_reextract: bool,
    pdf_timeout: float,
    title_hint: str | None = None,
    author_hint: str | None = None,
    language_hint: str | None = None,
) -> SourceProcessingOutcome:
    previous = inspect_pdf_extraction(output_root)
    if previous is not None and previous.already_extracted and not pdf_reextract:
        return previous

    try:
        try:
            from pdf.options import PDFExtractOptions
            from pdf.service import extract_pdf
        except ModuleNotFoundError:
            from scripts.pdf.options import PDFExtractOptions
            from scripts.pdf.service import extract_pdf

        options = PDFExtractOptions(
            backend=pdf_backend,
            reextract=pdf_reextract or bool(previous and not previous.already_extracted),
            timeout=pdf_timeout,
            title_hint=title_hint,
            author_hint=author_hint,
            language_hint=language_hint,
        )
        result = extract_pdf(source_path, output_root, options)
        outcome = _pdf_outcome_from_result(result, output_root)
        outcome.retried = True
        if (
            previous is not None
            and previous.already_extracted
            and outcome.extraction_status not in {"success", "partial"}
        ):
            previous.retried = True
            previous.error = outcome.error
            previous.warnings = _warning_list(
                previous.warnings, outcome.warnings
            )
            previous.attempts = outcome.attempts
            return previous
        return outcome
    except Exception as exc:
        return SourceProcessingOutcome(
            kind="pdf",
            extraction_status="failed",
            extraction_backend=pdf_backend or "auto",
            warnings=[f"PDF 提取失败: {exc}"],
            error=str(exc),
            attempts=[{"status": "failed", "error": str(exc)}],
            retried=True,
        )


def _process_video(
    source_path: Path,
    output_dir: Path,
    *,
    existing: bool,
    no_transcribe: bool,
    asr_executable: str,
    asr_model: str,
    asr_language: str,
    asr_timeout: float,
) -> SourceProcessingOutcome:
    transcript_meta: dict[str, Any] = {}
    transcript_meta_path = output_dir / "transcript.meta.json"
    if existing and transcript_meta_path.is_file():
        try:
            transcript_meta = read_json(transcript_meta_path)
        except (OSError, ValueError):
            transcript_meta = {}
        transcript_status = as_text(transcript_meta.get("status")) or "failed"
    elif no_transcribe:
        transcript_status = "skipped"
    else:
        transcript_status = "failed"

    retried = False
    if transcript_status != "success" and not no_transcribe:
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
        retried = transcript_status == "success"

    transcript_markdown = output_dir / "transcript.md"
    derived_path = (
        transcript_markdown
        if transcript_status == "success" and transcript_markdown.is_file()
        else None
    )
    return SourceProcessingOutcome(
        kind="video",
        derived_path=derived_path,
        transcript_status=transcript_status,
        transcript_tool=as_text(transcript_meta.get("tool")) or None,
        transcript_error=as_text(transcript_meta.get("error")) or None,
        retried=retried,
    )


def process_source(
    bundle: dict[str, Any],
    source_path: Path,
    output_dir: Path,
    *,
    existing: bool,
    no_transcribe: bool,
    asr_executable: str,
    asr_model: str,
    asr_language: str,
    asr_timeout: float,
    pdf_backend: str,
    pdf_reextract: bool,
    pdf_timeout: float,
) -> SourceProcessingOutcome:
    kind = as_text(bundle["content_type"])
    if kind == "pdf":
        pdf_meta = bundle.get("pdf") if isinstance(bundle.get("pdf"), dict) else {}
        outcome = _process_pdf(
            source_path,
            output_dir,
            pdf_backend=pdf_backend,
            pdf_reextract=pdf_reextract,
            pdf_timeout=pdf_timeout,
            title_hint=as_text(bundle.get("title")) or None,
            author_hint=as_text(bundle.get("author")) or None,
            language_hint=as_text(pdf_meta.get("language")) or None,
        )
        outcome.warnings = _warning_list(bundle.get("warnings"), outcome.warnings)
        return outcome
    if kind == "video":
        return _process_video(
            source_path,
            output_dir,
            existing=existing,
            no_transcribe=no_transcribe,
            asr_executable=asr_executable,
            asr_model=asr_model,
            asr_language=asr_language,
            asr_timeout=asr_timeout,
        )
    return SourceProcessingOutcome(kind=kind)


def entity_specs(bundle: dict[str, Any]) -> list[dict[str, str]]:
    if as_text(bundle["content_type"]) == "pdf":
        return []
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


def remove_frontmatter_keys(text: str, keys: set[str]) -> str:
    frontmatter, body = split_frontmatter(text)
    if not frontmatter:
        return text
    kept = [
        line
        for line in frontmatter[:-1]
        if not any(line.startswith(f"{key}:") for key in keys)
    ]
    return "\n".join([*kept, "---", "", body.rstrip()]) + "\n"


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
    processing: SourceProcessingOutcome,
    publisher_key: str | None,
    author_key: str | None,
    confidence: str,
    today: str,
) -> str:
    title = as_text(bundle["title"]).replace('"', "'")
    publisher = bundle.get("publisher") if isinstance(bundle.get("publisher"), dict) else {}
    pdf_meta = bundle.get("pdf") if isinstance(bundle.get("pdf"), dict) else {}
    is_pdf = processing.kind == "pdf"
    published_raw = as_text(bundle.get("published_at"))
    published = (
        optional_iso_date(published_raw)
        if is_pdf
        else parse_date(bundle.get("published_at"), today)
    )
    source_type = as_text(bundle.get("source_type")) or (
        "book" if is_pdf else as_text(bundle["content_type"])
    )
    location_todo = (
        "章节、页码或时间戳定位" if is_pdf else "章节或时间戳定位"
    )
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
            f"source_type: {source_type}",
            f'source_url: "{as_text(bundle.get("canonical_url"))}"',
        ]
    )
    if published:
        lines.append(f'published: "{published}"')
    lines.extend(
        [
            f'retrieved: "{today}"',
            f'captured_at: "{as_text(bundle.get("captured_at"))}"',
            f"platform: {bundle['platform']}",
            f'external_id: "{bundle["external_id"]}"',
            f'content_hash: "{bundle["content_hash"]}"',
        ]
    )
    if is_pdf:
        lines.extend(
            [
                f"extraction_status: {processing.extraction_status or 'failed'}",
                f"structure_status: {processing.structure_status or 'none'}",
                f"extraction_backend: {processing.extraction_backend or 'none'}",
                f"pdf_page_count: {processing.pdf_page_count or 0}",
                f"outline_source: {processing.outline_source or 'none'}",
                "printed_page_labels: "
                + ("true" if processing.printed_page_labels else "false"),
            ]
        )
    else:
        lines.extend(
            [
                f"transcript_status: {processing.transcript_status}",
                f"transcript_tool: {processing.transcript_tool or 'none'}",
            ]
        )
    lines.append("compile_status: pending")
    if not is_pdf:
        if publisher_key:
            lines.append(f"publisher_entity: entities/{publisher_key}")
        if author_key:
            lines.append(f"author_entity: entities/{author_key}")
    lines.extend(
        [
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
            f"- 发布时间：{published_raw or '未标注'}",
            f"- 原始链接：{as_text(bundle.get('canonical_url'))}",
        ]
    )
    if is_pdf:
        if as_text(pdf_meta.get("original_filename")):
            lines.append(f"- 原始文件名：{as_text(pdf_meta.get('original_filename'))}")
        if as_text(pdf_meta.get("language")):
            lines.append(f"- 语言：{as_text(pdf_meta.get('language'))}")
    lines.extend(
        [
            "",
            "## 关系",
            "",
        ]
    )
    if is_pdf:
        lines.extend(
            [
                f"- 作者：{as_text(bundle.get('author')) or '未标注'}",
                f"- 发布者：{as_text(publisher.get('name')) or '未标注'}",
                "- 本地 PDF 不自动创建作者或发布者实体。",
            ]
        )
    else:
        lines.extend(
            [
                f"- 发布者：[[entities/{publisher_key}|发布者实体]]",
                f"- 作者：[[entities/{author_key}|作者实体]]",
            ]
        )
    lines.extend(
        [
            "",
            render_extraction_section(source_path, derived_path, processing),
            "",
            "## 待办",
            "",
            "- [ ] 完成来源摘要与核心主张。",
            f"- [ ] 为关键事实补充{location_todo}。",
            "- [ ] 检查与现有概念、主题页面的关系。",
            "",
        ]
    )
    return "\n".join(lines)



def render_extraction_section(
    source_path: str,
    derived_path: str | None,
    processing: SourceProcessingOutcome,
) -> str:
    lines = ["## 提取与定位", "", f"- 原始文件：`{source_path}`"]
    if derived_path:
        lines.append(f"- 派生文本：`{derived_path}`")
    if processing.kind == "pdf":
        warnings = processing.warnings or []
        lines.extend(
            [
                f"- 提取状态：{processing.extraction_status or 'failed'}",
                f"- 结构状态：{processing.structure_status or 'none'}",
                f"- 提取后端：{processing.extraction_backend or 'none'}",
                f"- 页数：{processing.pdf_page_count or 0}",
                f"- 可提取文本页：{processing.text_page_count or 0}",
                f"- 章节数：{processing.chapter_count or 0}",
                f"- 表格数：{processing.table_count or 0}",
                f"- 图注数：{processing.figure_caption_count or 0}",
                "- 引用格式：`p. 印刷页码（PDF p. 物理页码）`",
            ]
        )
        if not processing.printed_page_labels:
            lines.append(
                "- 印刷页码：未检测到可靠 PDF PageLabels；无法确认时使用 "
                "`PDF p. 物理页码`"
            )
        if processing.error:
            lines.append(f"- 提取错误：{processing.error}")
        if warnings:
            lines.append("- 提取告警：")
            lines.extend(f"  - {warning}" for warning in warnings)
        else:
            lines.append("- 提取告警：无")
    else:
        lines.append(f"- 转录状态：{processing.transcript_status}")
    return "\n".join(lines).rstrip()


def replace_markdown_section(text: str, heading: str, replacement: str) -> str:
    """Replace one level-two Markdown section while preserving other edits."""

    marker = f"## {heading}"
    lines = text.splitlines()
    try:
        start = lines.index(marker)
    except ValueError:
        return text.rstrip() + "\n\n" + replacement.rstrip() + "\n"
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("## "):
            end = index
            break
    new_lines = replacement.rstrip().splitlines() + [""]
    return "\n".join(lines[:start] + new_lines + lines[end:]).rstrip() + "\n"


def source_page_path(root: Path, source_key: str) -> Path:
    return root / "wiki" / "sources" / f"{source_key}.md"


def upsert_source_page(
    root: Path,
    bundle: dict[str, Any],
    *,
    source_path: str,
    derived_path: str | None,
    processing: SourceProcessingOutcome,
    publisher_key: str | None,
    author_key: str | None,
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
                processing=processing,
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
        "captured_at": json.dumps(as_text(bundle.get("captured_at")), ensure_ascii=False),
        "content_hash": json.dumps(as_text(bundle.get("content_hash")), ensure_ascii=False),
        "confidence": confidence,
    }
    if processing.kind == "pdf":
        published = optional_iso_date(bundle.get("published_at"))
        if published:
            updates["published"] = json.dumps(published, ensure_ascii=False)
        updates.update(
            {
                "source_type": as_text(bundle.get("source_type")) or "book",
                "extraction_status": processing.extraction_status or "failed",
                "structure_status": processing.structure_status or "none",
                "extraction_backend": processing.extraction_backend or "none",
                "pdf_page_count": str(processing.pdf_page_count or 0),
                "outline_source": processing.outline_source or "none",
                "printed_page_labels": "true"
                if processing.printed_page_labels
                else "false",
            }
        )
    else:
        updates["published"] = json.dumps(
            parse_date(bundle.get("published_at"), today), ensure_ascii=False
        )
        updates.update(
            {
                "transcript_status": processing.transcript_status,
                "transcript_tool": processing.transcript_tool or "none",
            }
        )
        if publisher_key:
            updates["publisher_entity"] = f"entities/{publisher_key}"
        if author_key:
            updates["author_entity"] = f"entities/{author_key}"
    if compile_pending:
        updates["compile_status"] = "pending"
    if derived_path:
        updates["derived_path"] = json.dumps(derived_path, ensure_ascii=False)
    text = update_frontmatter(text, updates)
    if processing.kind == "pdf":
        text = remove_frontmatter_keys(
            text,
            {"publisher_entity", "author_entity", "transcript_status", "transcript_tool"},
        )
        if not optional_iso_date(bundle.get("published_at")):
            text = remove_frontmatter_keys(text, {"published"})
        if not derived_path:
            text = remove_frontmatter_keys(text, {"derived_path"})
        text = replace_markdown_section(
            text,
            "提取与定位",
            render_extraction_section(source_path, derived_path, processing),
        )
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


def append_log(
    root: Path,
    bundle: dict[str, Any],
    *,
    processing: SourceProcessingOutcome,
    today: str,
) -> None:
    log_path = root / "wiki" / "log.md"
    text = log_path.read_text(encoding="utf-8").rstrip()
    if processing.kind == "pdf":
        processing_line = (
            f"- 提取：{processing.extraction_status or 'failed'}"
            f"（{processing.extraction_backend or 'unknown'}）\n"
        )
    else:
        processing_line = f"- 转录：{processing.transcript_status}\n"
    entry = (
        f"\n\n## [{today}] import | {bundle['title']}\n\n"
        f"- 新增：`sources/{bundle['source_key']}`\n"
        f"- 原始资料：`{destination_dir(root, bundle).relative_to(root).as_posix()}`\n"
        f"{processing_line}"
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
    processing: SourceProcessingOutcome,
    publisher_key: str | None,
    author_key: str | None,
) -> Path:
    queue_dir = root / ".compile-queue"
    queue_dir.mkdir(parents=True, exist_ok=True)
    queue_path = queue_dir / f"{bundle['source_key']}-{bundle['capture_id']}.json"
    payload: dict[str, Any] = {
        "schema_version": 1,
        "status": "pending",
        "created_at": datetime.now().astimezone().isoformat(),
        "source_key": bundle["source_key"],
        "source_page": source_page.relative_to(root).as_posix(),
        "source_path": source_path.relative_to(root).as_posix(),
        "derived_path": _relative_to_root(root, derived_path),
        "platform": bundle["platform"],
        "content_type": bundle["content_type"],
        "external_id": bundle["external_id"],
        "title": bundle["title"],
        "transcript_status": processing.transcript_status,
        "transcript_tool": processing.transcript_tool or "none",
        "warnings": (
            _warning_list(bundle.get("warnings"), processing.warnings)
            if processing.kind == "pdf"
            else bundle.get("warnings", [])
        ),
    }
    if processing.kind == "pdf":
        payload.update(
            {
                "extraction_status": processing.extraction_status or "failed",
                "structure_status": processing.structure_status or "none",
                "extraction_backend": processing.extraction_backend or "none",
                "pdf_page_count": processing.pdf_page_count or 0,
                "text_page_count": processing.text_page_count or 0,
                "table_count": processing.table_count or 0,
                "figure_caption_count": processing.figure_caption_count or 0,
                "printed_page_labels": bool(processing.printed_page_labels),
            }
        )
        if processing.error:
            payload["extraction_error"] = processing.error
        structure_path = _relative_to_root(root, processing.structure_path)
        manifest_path = _relative_to_root(root, processing.manifest_path)
        if structure_path:
            payload["structure_path"] = structure_path
        if manifest_path:
            payload["manifest_path"] = manifest_path
        if processing.chapter_count is not None:
            payload["chapter_count"] = processing.chapter_count
    else:
        if publisher_key:
            payload["publisher_entity"] = f"entities/{publisher_key}"
        if author_key:
            payload["author_entity"] = f"entities/{author_key}"
    write_json(queue_path, payload)
    return queue_path


def _entity_keys(entities: list[dict[str, str]]) -> tuple[str | None, str | None]:
    publisher_key = next(
        (item["key"] for item in entities if item["role"] == "publisher"),
        None,
    )
    author_key = next(
        (item["key"] for item in entities if item["role"] == "author"),
        None,
    )
    return publisher_key, author_key


def _processing_confidence(processing: SourceProcessingOutcome) -> str:
    if processing.kind == "pdf":
        if processing.extraction_status in {"failed", "no_text_layer", "encrypted"}:
            return "low"
        return "medium"
    return "low" if processing.transcript_status == "failed" else "medium"


def _outcome_report_fields(
    root: Path, processing: SourceProcessingOutcome
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "derived_path": _relative_to_root(root, processing.derived_path),
        "transcript_status": processing.transcript_status,
        "transcript_tool": processing.transcript_tool,
        "transcript_error": processing.transcript_error,
    }
    if processing.kind != "pdf":
        return fields
    fields.update(
        {
            "pdf_status": processing.extraction_status or "failed",
            "extraction_status": processing.extraction_status or "failed",
            "structure_status": processing.structure_status or "none",
            "extraction_backend": processing.extraction_backend or "none",
            "backend_version": processing.backend_version,
            "pdf_page_count": processing.pdf_page_count,
            "text_page_count": processing.text_page_count,
            "chapter_count": processing.chapter_count,
            "table_count": processing.table_count,
            "figure_caption_count": processing.figure_caption_count,
            "printed_page_labels": processing.printed_page_labels,
            "outline_source": processing.outline_source,
            "manifest_path": _relative_to_root(root, processing.manifest_path),
            "structure_path": _relative_to_root(root, processing.structure_path),
            "warnings": processing.warnings or [],
            "extraction_error": processing.error,
            "attempts": processing.attempts or [],
        }
    )
    return fields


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
    pdf_backend: str = "auto",
    pdf_reextract: bool = False,
    pdf_timeout: float = 600.0,
    extract_only: bool = False,
) -> dict[str, Any]:
    bundle = load_bundle(bundle_dir)
    source_key = as_text(bundle["source_key"])
    kind = as_text(bundle["content_type"])
    existing = find_existing(root, bundle)
    today = date.today().isoformat()
    if existing is not None:
        source_page_existed = source_page_path(root, source_key).is_file()
        existing_manifest: dict[str, Any] = {}
        try:
            existing_manifest = read_json(existing / "bundle.json")
        except (OSError, ValueError):
            pass
        effective_bundle = dict(bundle)
        for field in (
            "bundle_id",
            "capture_id",
            "source_key",
            "external_id",
            "primary_path",
            "content_hash",
            "captured_at",
        ):
            if as_text(existing_manifest.get(field)):
                effective_bundle[field] = existing_manifest[field]
        output_dir = derived_dir(root, effective_bundle)
        source_path = existing / as_text(effective_bundle.get("primary_path"))
        previous = inspect_pdf_extraction(output_dir) if kind == "pdf" else None
        if (
            kind == "pdf"
            and previous is not None
            and previous.already_extracted
            and not pdf_reextract
        ):
            if move:
                shutil.rmtree(bundle_dir, ignore_errors=True)
            return {
                "status": "skipped",
                "source_key": source_key,
                "path": existing.relative_to(root).as_posix(),
                "reason": "相同内容哈希已存在",
                **_outcome_report_fields(root, previous),
            }
        processing = process_source(
            effective_bundle,
            source_path,
            output_dir,
            existing=True,
            no_transcribe=no_transcribe,
            asr_executable=asr_executable,
            asr_model=asr_model,
            asr_language=asr_language,
            asr_timeout=asr_timeout,
            pdf_backend=pdf_backend,
            pdf_reextract=pdf_reextract,
            pdf_timeout=pdf_timeout,
        )
        if processing.derived_path is not None and not processing.derived_path.is_file():
            processing.derived_path = None
        if extract_only and kind == "pdf":
            if move:
                shutil.rmtree(bundle_dir, ignore_errors=True)
            return {
                "status": "skipped",
                "source_key": source_key,
                "path": existing.relative_to(root).as_posix(),
                "reason": "相同内容哈希已存在",
                **_outcome_report_fields(root, processing),
            }

        entities = entity_specs(effective_bundle)
        for entity in entities:
            upsert_entity_page(
                root,
                entity,
                source_key=source_key,
                source_title=as_text(effective_bundle["title"]),
                platform=as_text(effective_bundle["platform"]),
                today=today,
            )
        publisher_key, author_key = _entity_keys(entities)
        metadata_changed = any(
            as_text(existing_manifest.get(field)) != as_text(bundle.get(field))
            for field in ("title", "author", "canonical_url", "published_at")
        )
        needs_compile = (
            metadata_changed or not source_page_existed or processing.retried
        )
        source_page = upsert_source_page(
            root,
            effective_bundle,
            source_path=source_path.relative_to(root).as_posix(),
            derived_path=_relative_to_root(root, processing.derived_path),
            processing=processing,
            publisher_key=publisher_key,
            author_key=author_key,
            confidence=_processing_confidence(processing),
            today=today,
            compile_pending=needs_compile,
        )
        queue_path: Path | None = None
        if needs_compile:
            queue_path = write_compile_queue(
                root,
                effective_bundle,
                source_page=source_page,
                source_path=source_path,
                derived_path=processing.derived_path,
                processing=processing,
                publisher_key=publisher_key,
                author_key=author_key,
            )
        if move:
            shutil.rmtree(bundle_dir, ignore_errors=True)
        result = {
            "status": "skipped",
            "source_key": source_key,
            "path": existing.relative_to(root).as_posix(),
            "reason": "相同内容哈希已存在",
            **_outcome_report_fields(root, processing),
        }
        if source_page is not None:
            result["source_page"] = source_page.relative_to(root).as_posix()
        if queue_path is not None:
            result["queue"] = queue_path.relative_to(root).as_posix()
        return result

    destination = destination_dir(root, bundle)
    move_tree(bundle_dir, destination)
    write_json(destination / "bundle.json", bundle)
    if move:
        shutil.rmtree(bundle_dir, ignore_errors=True)

    source_path = destination / as_text(bundle.get("primary_path"))
    output_dir = derived_dir(root, bundle)
    processing = process_source(
        bundle,
        source_path,
        output_dir,
        existing=False,
        no_transcribe=no_transcribe,
        asr_executable=asr_executable,
        asr_model=asr_model,
        asr_language=asr_language,
        asr_timeout=asr_timeout,
        pdf_backend=pdf_backend,
        pdf_reextract=pdf_reextract,
        pdf_timeout=pdf_timeout,
    )
    if processing.derived_path is not None and not processing.derived_path.is_file():
        processing.derived_path = None
    if extract_only and kind == "pdf":
        return {
            "status": "imported",
            "source_key": source_key,
            "path": destination.relative_to(root).as_posix(),
            **_outcome_report_fields(root, processing),
        }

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
    publisher_key, author_key = _entity_keys(entities)
    source_page = upsert_source_page(
        root,
        bundle,
        source_path=source_path.relative_to(root).as_posix(),
        derived_path=_relative_to_root(root, processing.derived_path),
        processing=processing,
        publisher_key=publisher_key,
        author_key=author_key,
        confidence=_processing_confidence(processing),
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
        derived_path=processing.derived_path,
        processing=processing,
        publisher_key=publisher_key,
        author_key=author_key,
    )
    append_log(root, bundle, processing=processing, today=today)
    result = {
        "status": "imported",
        "source_key": source_key,
        "path": destination.relative_to(root).as_posix(),
        "source_page": source_page.relative_to(root).as_posix(),
        "queue": queue_path.relative_to(root).as_posix(),
        **_outcome_report_fields(root, processing),
    }
    if publisher_key:
        result["publisher_entity"] = f"entities/{publisher_key}"
    if author_key:
        result["author_entity"] = f"entities/{author_key}"
    return result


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
    pdf_backend: str = "auto",
    pdf_reextract: bool = False,
    pdf_timeout: float = 600.0,
    extract_only: bool = False,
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
                pdf_backend=pdf_backend,
                pdf_reextract=pdf_reextract,
                pdf_timeout=pdf_timeout,
                extract_only=extract_only,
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
    parser.add_argument(
        "--pdf-backend",
        choices=("auto", "pymupdf", "poppler", "pypdf"),
        default="auto",
        help="PDF extraction backend, default auto",
    )
    parser.add_argument(
        "--pdf-reextract",
        action="store_true",
        help="Create a new PDF extraction version even when one already exists",
    )
    parser.add_argument(
        "--pdf-timeout",
        type=float,
        default=600.0,
        help="External Poppler timeout seconds, default 600",
    )
    parser.add_argument(
        "--extract-only",
        action="store_true",
        help="For PDFs, store and extract without creating wiki pages or queue entries",
    )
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
            pdf_backend=args.pdf_backend,
            pdf_reextract=args.pdf_reextract,
            pdf_timeout=args.pdf_timeout,
            extract_only=args.extract_only,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in report.get("results", []):
            print(f"[{item['status']}] {item.get('source_key') or item.get('bundle')}")
            if item.get("source_page"):
                print(f"  来源页: {item['source_page']}")
            if item.get("queue"):
                print(f"  编译队列: {item['queue']}")
            if item.get("derived_path"):
                print(f"  派生文本: {item['derived_path']}")
            if item.get("pdf_status"):
                print(
                    "  PDF 状态: "
                    f"{item['pdf_status']} / {item.get('extraction_backend') or 'none'}"
                )
            if item.get("error"):
                print(f"  错误: {item['error']}")
            if item.get("extraction_error"):
                print(f"  PDF 错误: {item['extraction_error']}")
            if item.get("transcript_error"):
                print(f"  转录告警: {item['transcript_error']}")
            for warning in item.get("warnings", []):
                print(f"  PDF 告警: {warning}")
        print(
            f"汇总: imported={report['imported']}, skipped={report['skipped']}, "
            f"failed={report['failed']}"
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
