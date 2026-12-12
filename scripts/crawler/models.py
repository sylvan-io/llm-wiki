"""Shared data models for platform adapters and persistence."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


@dataclass(frozen=True)
class AccountRef:
    platform: str
    name: str
    external_id: str
    source_url: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "external_id": self.external_id,
            "source_url": self.source_url,
        }


@dataclass(frozen=True)
class ArticleRef:
    external_id: str
    title: str
    url: str
    canonical_url: str
    published_at: datetime | None = None
    author: str = ""
    cover_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "external_id": self.external_id,
            "title": self.title,
            "url": self.url,
            "canonical_url": self.canonical_url,
            "published_at": (
                self.published_at.isoformat() if self.published_at else None
            ),
            "author": self.author,
            "cover_url": self.cover_url,
        }


@dataclass
class AssetRecord:
    kind: str
    source_url: str
    local_path: str | None = None
    status: str = "pending"
    error: str | None = None
    content_type: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "source_url": self.source_url,
            "local_path": self.local_path,
            "status": self.status,
            "error": self.error,
            "content_type": self.content_type,
        }


@dataclass
class ArticleDocument:
    account: AccountRef
    article: ArticleRef
    markdown_body: str
    assets: list[AssetRecord] = field(default_factory=list)
    cover_asset: AssetRecord | None = None
    warnings: list[str] = field(default_factory=list)

    def metadata(self, captured_at: datetime) -> dict[str, Any]:
        metadata: dict[str, Any] = {
            "schema_version": 1,
            "platform": self.account.platform,
            "account": self.account.to_dict(),
            "article": self.article.to_dict(),
            "captured_at": captured_at.isoformat(),
            "markdown_file": "article.md",
            "assets": [asset.to_dict() for asset in self.assets],
            "cover_asset": (
                self.cover_asset.to_dict() if self.cover_asset is not None else None
            ),
            "warnings": list(self.warnings),
        }
        return metadata


class CrawlStatus(str, Enum):
    SUCCESS = "success"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass
class CrawlItemResult:
    status: CrawlStatus
    title: str
    url: str
    path: str | None = None
    error: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class CrawlSummary:
    results: list[CrawlItemResult] = field(default_factory=list)

    @property
    def success_count(self) -> int:
        return sum(item.status is CrawlStatus.SUCCESS for item in self.results)

    @property
    def skipped_count(self) -> int:
        return sum(item.status is CrawlStatus.SKIPPED for item in self.results)

    @property
    def failed_count(self) -> int:
        return sum(item.status is CrawlStatus.FAILED for item in self.results)

    @property
    def warning_count(self) -> int:
        return sum(len(item.warnings) for item in self.results)

    @property
    def has_failures(self) -> bool:
        return self.failed_count > 0


@dataclass(frozen=True)
class VideoRef:
    external_id: str
    title: str
    url: str
    canonical_url: str
    published_at: datetime | None = None
    author: str = ""
    author_id: str = ""
    cover_url: str = ""
    description: str = ""
    duration_seconds: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "external_id": self.external_id,
            "title": self.title,
            "url": self.url,
            "canonical_url": self.canonical_url,
            "published_at": (
                self.published_at.isoformat() if self.published_at else None
            ),
            "author": self.author,
            "author_id": self.author_id,
            "cover_url": self.cover_url,
            "description": self.description,
            "duration_seconds": self.duration_seconds,
        }


@dataclass(frozen=True)
class NoteRef:
    """A Douyin image-note whose content is text plus ordered images."""

    external_id: str
    title: str
    url: str
    canonical_url: str
    published_at: datetime | None = None
    author: str = ""
    author_id: str = ""
    cover_url: str = ""
    description: str = ""
    image_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "external_id": self.external_id,
            "title": self.title,
            "url": self.url,
            "canonical_url": self.canonical_url,
            "published_at": (
                self.published_at.isoformat() if self.published_at else None
            ),
            "author": self.author,
            "author_id": self.author_id,
            "cover_url": self.cover_url,
            "description": self.description,
            "image_count": self.image_count,
        }


@dataclass
class VideoDocument:
    account: AccountRef
    video: VideoRef
    assets: list[AssetRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    play_auth_source: str = ""
    download_backend: str = ""
    selected_track: dict[str, Any] | None = None

    def metadata(self, captured_at: datetime) -> dict[str, Any]:
        metadata = {
            "schema_version": 1,
            "platform": self.account.platform,
            "account": self.account.to_dict(),
            "video": self.video.to_dict(),
            "captured_at": captured_at.isoformat(),
            "download_info": {
                "backend": self.download_backend or self.play_auth_source,
                "selected_track": self.selected_track,
            },
            "assets": [asset.to_dict() for asset in self.assets],
            "warnings": list(self.warnings),
        }
        if self.play_auth_source:
            metadata["video_play_auth"] = {
                "source": self.play_auth_source,
                "selected_track": self.selected_track,
            }
        return metadata


@dataclass
class NoteDocument:
    account: AccountRef
    note: NoteRef
    assets: list[AssetRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    download_backend: str = "douyin-note"

    def metadata(self, captured_at: datetime) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "platform": self.account.platform,
            "content_type": "note",
            "account": self.account.to_dict(),
            "note": self.note.to_dict(),
            "captured_at": captured_at.isoformat(),
            "note_file": "note.md",
            "download_info": {"backend": self.download_backend},
            "assets": [asset.to_dict() for asset in self.assets],
            "warnings": list(self.warnings),
        }
