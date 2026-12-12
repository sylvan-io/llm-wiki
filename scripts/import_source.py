#!/usr/bin/env python3
"""Import integrated crawler source bundles into an initialized LLM Wiki."""

from __future__ import annotations

import argparse
import hashlib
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


def srt_to_markdown(text: str) -> str:
    chunks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip())
    sections: list[str] = []
    for chunk in chunks:
        lines = [line.strip() for line in chunk.splitlines() if line.strip()]
        if len(lines) < 2:
            continue
        if re.fullmatch(r"\d+", lines[0]):
            lines = lines[1:]
        if not lines or "-->" not in lines[0]:
            continue
        start = lines[0].split("-->", 1)[0]
        content = "\n".join(lines[1:]).strip()
        if content:
            sections.append(f"## {normalize_timestamp(start)}\n\n{content}")
    return "\n\n".join(sections).strip() + "\n"


def transcribe_video(
    video_path: Path,
    output_dir: Path,
    *,
    executable: str,
    model: str,
    language: str,
    timeout: float,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    meta: dict[str, Any] = {
        "tool": "faster-whisper",
        "model": model,
        "language": language,
        "status": "failed",
        "error": None,
        "srt": None,
        "markdown": None,
    }
    resolved = shutil.which(executable) if executable else None
    if resolved is None:
        meta["error"] = f"未找到 faster-whisper: {executable}"
        write_json(output_dir / "transcript.meta.json", meta)
        return meta

    command = [
        resolved,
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
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        meta["error"] = "faster-whisper 转录超时"
        write_json(output_dir / "transcript.meta.json", meta)
        return meta
    except OSError as exc:
        meta["error"] = f"无法执行 faster-whisper: {exc}"
        write_json(output_dir / "transcript.meta.json", meta)
        return meta

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        meta["error"] = detail[-2000:] or "faster-whisper 转录失败"
        write_json(output_dir / "transcript.meta.json", meta)
        return meta

    candidates = sorted(output_dir.rglob("*.srt"), key=lambda path: path.stat().st_mtime)
    if not candidates:
        meta["error"] = "faster-whisper 未生成 SRT 文件"
        write_json(output_dir / "transcript.meta.json", meta)
        return meta
    srt_path = output_dir / "transcript.srt"
    if candidates[0] != srt_path:
        os.replace(candidates[0], srt_path)
    markdown_path = output_dir / "transcript.md"
    markdown_path.write_text(
        srt_to_markdown(srt_path.read_text(encoding="utf-8", errors="replace")),
        encoding="utf-8",
    )
    meta.update(
        {
            "status": "success",
            "srt": "transcript.srt",
            "markdown": "transcript.md",
        }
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
            "transcript_tool: faster-whisper",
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
        needs_compile = metadata_changed or not source_page_existed
        source_page = upsert_source_page(
            root,
            bundle,
            source_path=source_path.relative_to(root).as_posix(),
            derived_path=derived_path.relative_to(root).as_posix() if derived_path else None,
            transcript_status=transcript_status,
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
    transcript_meta: dict[str, Any]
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
        )
        transcript_status = as_text(transcript_meta.get("status")) or "failed"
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
    )
    append_log(root, bundle, transcript_status=transcript_status, today=today)
    return {
        "status": "imported",
        "source_key": source_key,
        "path": destination.relative_to(root).as_posix(),
        "source_page": source_page.relative_to(root).as_posix(),
        "derived_path": derived_path.relative_to(root).as_posix() if derived_path else None,
        "transcript_status": transcript_status,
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
    parser.add_argument("--faster-whisper", default="faster-whisper", help="faster-whisper executable")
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
            asr_executable=args.faster_whisper,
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
        print(
            f"汇总: imported={report['imported']}, skipped={report['skipped']}, "
            f"failed={report['failed']}"
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
