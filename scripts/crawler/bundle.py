"""Build normalized source bundles consumed by the LLM Wiki importer."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import CrawlerError
from .utils import SHANGHAI_TZ, short_hash, slugify_component


def _as_text(value: Any) -> str:
    return str(value or "").strip()


def _content_type(metadata: dict[str, Any]) -> str:
    explicit = _as_text(metadata.get("content_type"))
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
    raise CrawlerError("metadata.json 缺少可识别的内容类型")


def _content(metadata: dict[str, Any], content_type: str) -> dict[str, Any]:
    value = metadata.get(content_type)
    if not isinstance(value, dict):
        raise CrawlerError(f"metadata.json 缺少 {content_type} 内容信息")
    return value


def _primary_path(content_type: str) -> str:
    return {
        "article": "article.md",
        "note": "note.md",
        "video": "video.mp4",
        "pdf": "document.pdf",
    }[content_type]


def _source_key(platform: str, content_type: str, external_id: str) -> str:
    platform_part = slugify_component(platform, fallback="source", max_length=24)
    identity_length = 16 if content_type == "pdf" else 64
    identity = slugify_component(
        external_id, fallback="unknown", max_length=identity_length
    )
    return f"{platform_part}-{content_type}-{identity}"


def _captured_at(metadata: dict[str, Any]) -> datetime:
    raw = _as_text(metadata.get("captured_at"))
    if raw:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=SHANGHAI_TZ)
            return parsed.astimezone(SHANGHAI_TZ)
        except ValueError:
            pass
    return datetime.now(tz=SHANGHAI_TZ)


def sha256_file(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _role_for(path: Path, bundle_dir: Path, primary_path: str) -> str:
    relative = path.relative_to(bundle_dir).as_posix()
    if relative == primary_path:
        return "primary"
    if path.name == "metadata.json":
        return "metadata"
    if path.suffix.lower() in {".srt", ".vtt", ".ass", ".ssa"}:
        return "transcript"
    lowered = path.name.lower()
    if lowered.startswith("cover"):
        return "cover"
    if lowered.startswith("image"):
        return "image"
    return "asset"


def build_manifest(item_dir: Path) -> dict[str, Any]:
    """Create or refresh ``bundle.json`` for one crawler output directory."""

    item_dir = item_dir.expanduser().resolve()
    metadata_path = item_dir / "metadata.json"
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CrawlerError(f"无法读取 metadata.json: {metadata_path}: {exc}") from exc
    except ValueError as exc:
        raise CrawlerError(f"metadata.json 不是有效 JSON: {metadata_path}") from exc
    if not isinstance(metadata, dict):
        raise CrawlerError(f"metadata.json 顶层必须是对象: {metadata_path}")

    platform = _as_text(metadata.get("platform"))
    if not platform:
        raise CrawlerError(f"metadata.json 缺少 platform: {metadata_path}")
    content_type = _content_type(metadata)
    content = _content(metadata, content_type)
    external_id = _as_text(content.get("external_id"))
    if not external_id:
        raise CrawlerError(f"metadata.json 缺少内容 external_id: {metadata_path}")

    primary_path = _primary_path(content_type)
    primary_file = item_dir / primary_path
    if not primary_file.is_file():
        raise CrawlerError(f"来源缺少主文件 {primary_path}: {item_dir}")
    primary_hash = sha256_file(primary_file)
    captured_at = _captured_at(metadata)
    capture_id = f"{captured_at.strftime('%Y%m%dT%H%M%S')}_{primary_hash[:8]}"
    source_key = _source_key(platform, content_type, external_id)

    account = metadata.get("account")
    if not isinstance(account, dict):
        account = {}
    author = _as_text(content.get("author")) or _as_text(account.get("name"))
    author_id = _as_text(content.get("author_id"))

    files: list[dict[str, Any]] = []
    for path in sorted(item_dir.rglob("*")):
        if not path.is_file() or path.name in {".DS_Store", "bundle.json"}:
            continue
        relative = path.relative_to(item_dir).as_posix()
        files.append(
            {
                "path": relative,
                "role": _role_for(path, item_dir, primary_path),
                "sha256": sha256_file(path),
                "content_type": mimetypes.guess_type(path.name)[0]
                or "application/octet-stream",
                "size": path.stat().st_size,
            }
        )

    manifest: dict[str, Any] = {
        "schema_version": 2,
        "manifest_id": uuid.uuid4().hex,
        "bundle_id": capture_id,
        "capture_id": capture_id,
        "source_key": source_key,
        "platform": platform,
        "content_type": content_type,
        "external_id": external_id,
        "canonical_url": _as_text(content.get("canonical_url"))
        or _as_text(content.get("url")),
        "title": _as_text(content.get("title")) or source_key,
        "author": author,
        "author_id": author_id,
        "publisher": {
            "name": _as_text(account.get("name")),
            "external_id": _as_text(account.get("external_id")),
            "source_url": _as_text(account.get("source_url")),
        },
        "published_at": _as_text(content.get("published_at")) or None,
        "captured_at": captured_at.isoformat(),
        "duration_seconds": content.get("duration_seconds"),
        "primary_path": primary_path,
        "content_hash": primary_hash,
        "files": files,
        "derived": [],
        "warnings": list(metadata.get("warnings", [])),
    }

    target = item_dir / "bundle.json"
    temporary = item_dir / f".bundle-{uuid.uuid4().hex[:8]}.json"
    temporary.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    return manifest


def source_key_for_values(platform: str, content_type: str, external_id: str) -> str:
    """Expose the same stable source key to tests and callers."""

    return _source_key(platform, content_type, external_id)


def short_identity_hash(value: str, length: int = 12) -> str:
    """Stable short hash used for entity page file names."""

    return short_hash(value, length)
