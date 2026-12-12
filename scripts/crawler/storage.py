"""Atomic article-directory storage and Markdown rendering."""

from __future__ import annotations

import json
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from .errors import StoreConflict
from .models import (
    AccountRef,
    ArticleDocument,
    ArticleRef,
    NoteDocument,
    NoteRef,
    VideoDocument,
    VideoRef,
)
from .utils import SHANGHAI_TZ, account_folder_name, canonicalize_url, slugify_component


def _as_path(value: Any) -> str:
    return str(value or "").strip()


def render_markdown(document: ArticleDocument, captured_at: datetime) -> str:
    article = document.article
    front_matter = {
        "title": article.title,
        "account": document.account.name,
        "author": article.author,
        "published_at": article.published_at.isoformat() if article.published_at else None,
        "source_url": article.canonical_url,
        "article_id": article.external_id,
        "captured_at": captured_at.isoformat(),
        "warnings": list(document.warnings),
    }
    yaml_text = yaml.safe_dump(
        front_matter,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    ).strip()
    parts = ["---", yaml_text, "---", "", f"# {article.title}", ""]
    if document.cover_asset and document.cover_asset.local_path:
        parts.extend([f"![封面]({document.cover_asset.local_path})", ""])
    if document.markdown_body.strip():
        parts.extend([document.markdown_body.strip(), ""])
    return "\n".join(parts)


def render_note_markdown(document: NoteDocument, captured_at: datetime) -> str:
    note = document.note
    front_matter = {
        "title": note.title,
        "account": document.account.name,
        "author": note.author,
        "published_at": note.published_at.isoformat() if note.published_at else None,
        "source_url": note.canonical_url,
        "note_id": note.external_id,
        "captured_at": captured_at.isoformat(),
        "warnings": list(document.warnings),
    }
    yaml_text = yaml.safe_dump(
        front_matter,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    ).strip()
    parts = ["---", yaml_text, "---", "", f"# {note.title}", ""]
    if note.description and note.description != note.title:
        parts.extend([note.description, ""])

    image_index = 0
    for asset in document.assets:
        if asset.kind != "image":
            continue
        image_index += 1
        target = asset.local_path or asset.source_url
        if target:
            parts.extend([f"![图 {image_index}]({target})", ""])
    return "\n".join(parts).rstrip() + "\n"


class StagedArticle:
    """A staging directory that becomes the final article folder atomically."""

    def __init__(
        self,
        store: "ArticleStore",
        account: AccountRef,
        article: ArticleRef,
        *,
        final_dir: Path | None = None,
    ) -> None:
        self.store = store
        self.account = account
        self.article = article
        self.final_dir = final_dir or store.article_dir(account, article)
        self.final_dir.parent.mkdir(parents=True, exist_ok=True)
        self.staging_dir = (
            self.final_dir.parent
            / f".tmp-{article.external_id}-{uuid.uuid4().hex[:8]}"
        )
        self.assets_dir = self.staging_dir / "assets"
        self.assets_dir.mkdir(parents=True)
        self._finished = False

    def __enter__(self) -> "StagedArticle":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if not self._finished:
            shutil.rmtree(self.staging_dir, ignore_errors=True)

    def commit(self, document: ArticleDocument, *, force: bool = False) -> Path:
        if document.article.external_id != self.article.external_id:
            raise StoreConflict("文章 ID 在抓取过程中发生变化，拒绝覆盖错误目录")
        captured_at = datetime.now(tz=SHANGHAI_TZ)
        markdown = render_markdown(document, captured_at)
        metadata = document.metadata(captured_at)
        (self.staging_dir / "article.md").write_text(markdown, encoding="utf-8")
        (self.staging_dir / "metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        if self.final_dir.exists() and not force:
            raise StoreConflict(f"文章目录已存在: {self.final_dir}")

        backup: Path | None = None
        try:
            if self.final_dir.exists():
                backup = self.final_dir.with_name(
                    f".old-{self.final_dir.name}-{uuid.uuid4().hex[:8]}"
                )
                self.final_dir.rename(backup)
            self.staging_dir.rename(self.final_dir)
            self._finished = True
            if backup is not None:
                shutil.rmtree(backup, ignore_errors=True)
            return self.final_dir
        except Exception:
            if not self.final_dir.exists() and backup is not None and backup.exists():
                backup.rename(self.final_dir)
            raise


class ArticleStore:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir.expanduser().resolve()

    def account_dir(self, account: AccountRef) -> Path:
        return self.output_dir / account_folder_name(account.name, account.external_id)

    def article_dir(self, account: AccountRef, article: ArticleRef) -> Path:
        date_prefix = (
            article.published_at.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d")
            if article.published_at
            else "unknown-date"
        )
        title = slugify_component(article.title, fallback="untitled", max_length=60)
        return self.account_dir(account) / f"{date_prefix}_{title}_{article.external_id}"

    def find_existing(self, account: AccountRef, article: ArticleRef) -> Path | None:
        candidates: list[Path] = []
        preferred = self.account_dir(account)
        if preferred.exists():
            candidates.extend(preferred.glob("*/metadata.json"))
        # Account names can change. Fall back to scanning metadata for the same
        # external account id so we do not create a duplicate account folder.
        if self.output_dir.exists():
            for metadata_path in self.output_dir.glob("*/*/metadata.json"):
                if preferred not in metadata_path.parents:
                    candidates.append(metadata_path)

        canonical = canonicalize_url(article.canonical_url or article.url)
        seen: set[Path] = set()
        for metadata_path in candidates:
            if metadata_path in seen:
                continue
            seen.add(metadata_path)
            try:
                data = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            account_data = data.get("account", {})
            article_data = data.get("article", {})
            if not isinstance(account_data, dict) or not isinstance(article_data, dict):
                continue
            if _as_path(account_data.get("external_id")) != account.external_id:
                continue
            existing_id = _as_path(article_data.get("external_id"))
            existing_url = canonicalize_url(
                _as_path(article_data.get("canonical_url")) or _as_path(article_data.get("url"))
            )
            if existing_id == article.external_id or (
                canonical and existing_url == canonical
            ):
                return metadata_path.parent
        return None

    def stage(
        self,
        account: AccountRef,
        article: ArticleRef,
        *,
        final_dir: Path | None = None,
    ) -> StagedArticle:
        return StagedArticle(self, account, article, final_dir=final_dir)

    def article_title_at(self, path: Path) -> str | None:
        try:
            data = json.loads((path / "metadata.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        article = data.get("article", {})
        if not isinstance(article, dict):
            return None
        title = _as_path(article.get("title"))
        return title or None


class StagedVideo:
    """A staging directory that becomes the final video folder atomically."""

    def __init__(
        self,
        store: "VideoStore",
        account: AccountRef,
        video: VideoRef,
        *,
        final_dir: Path | None = None,
    ) -> None:
        self.store = store
        self.account = account
        self.video = video
        self.final_dir = final_dir or store.video_dir(account, video)
        self.final_dir.parent.mkdir(parents=True, exist_ok=True)
        self.staging_dir = (
            self.final_dir.parent / f".tmp-{video.external_id}-{uuid.uuid4().hex[:8]}"
        )
        self.staging_dir.mkdir(parents=True)
        self._finished = False

    def __enter__(self) -> "StagedVideo":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if not self._finished:
            shutil.rmtree(self.staging_dir, ignore_errors=True)

    def commit(self, document: VideoDocument, *, force: bool = False) -> Path:
        if document.video.external_id != self.video.external_id:
            raise StoreConflict("视频 ID 在抓取过程中发生变化，拒绝覆盖错误目录")
        captured_at = datetime.now(tz=SHANGHAI_TZ)
        metadata = document.metadata(captured_at)
        (self.staging_dir / "metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        if self.final_dir.exists() and not force:
            raise StoreConflict(f"视频目录已存在: {self.final_dir}")

        backup: Path | None = None
        try:
            if self.final_dir.exists():
                backup = self.final_dir.with_name(
                    f".old-{self.final_dir.name}-{uuid.uuid4().hex[:8]}"
                )
                self.final_dir.rename(backup)
            self.staging_dir.rename(self.final_dir)
            self._finished = True
            if backup is not None:
                shutil.rmtree(backup, ignore_errors=True)
            return self.final_dir
        except Exception:
            if not self.final_dir.exists() and backup is not None and backup.exists():
                backup.rename(self.final_dir)
            raise


class StagedNote:
    """A staging directory that becomes the final image-note folder atomically."""

    def __init__(
        self,
        store: "VideoStore",
        account: AccountRef,
        note: NoteRef,
        *,
        final_dir: Path | None = None,
    ) -> None:
        self.store = store
        self.account = account
        self.note = note
        self.final_dir = final_dir or store.note_dir(account, note)
        self.final_dir.parent.mkdir(parents=True, exist_ok=True)
        self.staging_dir = (
            self.final_dir.parent / f".tmp-{note.external_id}-{uuid.uuid4().hex[:8]}"
        )
        self.staging_dir.mkdir(parents=True)
        self._finished = False

    def __enter__(self) -> "StagedNote":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if not self._finished:
            shutil.rmtree(self.staging_dir, ignore_errors=True)

    def commit(self, document: NoteDocument, *, force: bool = False) -> Path:
        if document.note.external_id != self.note.external_id:
            raise StoreConflict("图文 ID 在抓取过程中发生变化，拒绝覆盖错误目录")
        captured_at = datetime.now(tz=SHANGHAI_TZ)
        markdown = render_note_markdown(document, captured_at)
        metadata = document.metadata(captured_at)
        (self.staging_dir / "note.md").write_text(markdown, encoding="utf-8")
        (self.staging_dir / "metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        if self.final_dir.exists() and not force:
            raise StoreConflict(f"图文目录已存在: {self.final_dir}")

        backup: Path | None = None
        try:
            if self.final_dir.exists():
                backup = self.final_dir.with_name(
                    f".old-{self.final_dir.name}-{uuid.uuid4().hex[:8]}"
                )
                self.final_dir.rename(backup)
            self.staging_dir.rename(self.final_dir)
            self._finished = True
            if backup is not None:
                shutil.rmtree(backup, ignore_errors=True)
            return self.final_dir
        except Exception:
            if not self.final_dir.exists() and backup is not None and backup.exists():
                backup.rename(self.final_dir)
            raise


class VideoStore:
    """Persist downloaded videos, image notes, and their metadata."""

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir.expanduser().resolve()

    def account_dir(self, account: AccountRef) -> Path:
        return self.output_dir / account_folder_name(account.name, account.external_id)

    def video_dir(self, account: AccountRef, video: VideoRef) -> Path:
        date_prefix = (
            video.published_at.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d")
            if video.published_at
            else "unknown-date"
        )
        title = slugify_component(video.title, fallback="douyin-video", max_length=60)
        return self.account_dir(account) / f"{date_prefix}_{title}_{video.external_id}"

    def note_dir(self, account: AccountRef, note: NoteRef) -> Path:
        date_prefix = (
            note.published_at.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d")
            if note.published_at
            else "unknown-date"
        )
        title = slugify_component(note.title, fallback="douyin-note", max_length=60)
        return self.account_dir(account) / f"{date_prefix}_{title}_{note.external_id}"

    def find_existing_by_id(
        self, video_id: str, *, platform: str = "douyin"
    ) -> Path | None:
        if not self.output_dir.exists():
            return None
        for metadata_path in self.output_dir.glob("*/*/metadata.json"):
            try:
                data = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if data.get("platform") != platform:
                continue
            content_data = data.get("video") or data.get("note") or {}
            if not isinstance(content_data, dict):
                continue
            if _as_path(content_data.get("external_id")) == video_id:
                return metadata_path.parent
        return None

    def find_existing(self, account: AccountRef, video: VideoRef) -> Path | None:
        return self.find_existing_by_id(video.external_id, platform=account.platform)

    def find_existing_note(self, account: AccountRef, note: NoteRef) -> Path | None:
        return self.find_existing_by_id(note.external_id, platform=account.platform)

    def stage(
        self,
        account: AccountRef,
        video: VideoRef,
        *,
        final_dir: Path | None = None,
    ) -> StagedVideo:
        return StagedVideo(self, account, video, final_dir=final_dir)

    def stage_note(
        self,
        account: AccountRef,
        note: NoteRef,
        *,
        final_dir: Path | None = None,
    ) -> StagedNote:
        return StagedNote(self, account, note, final_dir=final_dir)

    def video_title_at(self, path: Path) -> str | None:
        try:
            data = json.loads((path / "metadata.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        video = data.get("video", {})
        if not isinstance(video, dict):
            return None
        title = _as_path(video.get("title"))
        return title or None

    def note_title_at(self, path: Path) -> str | None:
        try:
            data = json.loads((path / "metadata.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        note = data.get("note", {})
        if not isinstance(note, dict):
            return None
        title = _as_path(note.get("title"))
        return title or None
