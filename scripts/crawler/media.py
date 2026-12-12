"""Download WeChat media and convert article HTML to local Markdown."""

from __future__ import annotations

import mimetypes
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup, Tag
from markdownify import markdownify

from .models import AssetRecord

_SAFE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".bmp",
    ".mp4", ".m4v", ".mov", ".webm", ".ogv",
    ".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac",
}
_CONTENT_TYPE_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/wav": ".wav",
    "audio/ogg": ".ogg",
}


class MediaDownloader:
    """Stream media to disk with the browser's cookies and referer."""

    def __init__(
        self,
        *,
        cookies: list[dict[str, Any]] | None = None,
        user_agent: str,
        assets_dir: Path,
        timeout: float = 30.0,
        max_bytes: int = 200 * 1024 * 1024,
        session: requests.Session | None = None,
    ) -> None:
        self.assets_dir = assets_dir
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "User-Agent": user_agent,
                "Accept": "image/avif,image/webp,image/apng,image/*,video/*,audio/*,*/*;q=0.8",
            }
        )
        if cookies:
            for cookie in cookies:
                name = str(cookie.get("name", "") or "")
                value = str(cookie.get("value", "") or "")
                if not name:
                    continue
                try:
                    self.session.cookies.set(
                        name,
                        value,
                        domain=str(cookie.get("domain", "") or ""),
                        path=str(cookie.get("path", "") or "/"),
                    )
                except (AttributeError, ValueError, TypeError):
                    continue

    def _extension(self, url: str, content_type: str) -> str:
        suffix = Path(unquote(urlsplit(url).path)).suffix.lower()
        if suffix in _SAFE_EXTENSIONS:
            return suffix
        normalized_type = content_type.split(";", 1)[0].strip().lower()
        if normalized_type in _CONTENT_TYPE_EXTENSIONS:
            return _CONTENT_TYPE_EXTENSIONS[normalized_type]
        guessed = mimetypes.guess_extension(normalized_type) if normalized_type else None
        if guessed in _SAFE_EXTENSIONS:
            return guessed
        return ".bin"

    def download(
        self,
        url: str,
        *,
        kind: str,
        stem: str,
        referer: str,
        local_path_prefix: str = "assets",
    ) -> tuple[AssetRecord, Path | None]:
        record = AssetRecord(kind=kind, source_url=url)
        if not url or url.startswith(("data:", "blob:")):
            record.status = "failed"
            record.error = "不支持 data/blob 资源"
            return record, None

        part_path: Path | None = None
        try:
            with self.session.get(
                url,
                stream=True,
                timeout=(min(10.0, self.timeout), self.timeout),
                headers={"Referer": referer},
            ) as response:
                response.raise_for_status()
                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
                record.content_type = content_type or None
                if content_type in {"text/html", "application/xhtml+xml"}:
                    raise ValueError(f"资源返回了网页内容 ({content_type})")

                content_length = response.headers.get("Content-Length")
                if content_length and int(content_length) > self.max_bytes:
                    raise ValueError(
                        f"资源大小超过限制 ({int(content_length)} > {self.max_bytes} bytes)"
                    )

                extension = self._extension(url, content_type)
                self.assets_dir.mkdir(parents=True, exist_ok=True)
                final_path = self.assets_dir / f"{stem}{extension}"
                part_path = final_path.with_suffix(final_path.suffix + ".part")
                written = 0
                with part_path.open("wb") as handle:
                    for chunk in response.iter_content(chunk_size=64 * 1024):
                        if not chunk:
                            continue
                        written += len(chunk)
                        if written > self.max_bytes:
                            raise ValueError(f"资源大小超过限制 ({self.max_bytes} bytes)")
                        handle.write(chunk)
                if written == 0:
                    raise ValueError("资源内容为空")
                part_path.replace(final_path)
            prefix = local_path_prefix.strip("/")
            record.local_path = (
                f"{prefix}/{final_path.name}" if prefix else final_path.name
            )
            record.status = "success"
            return record, final_path
        except (requests.RequestException, OSError, ValueError) as exc:
            if part_path is not None:
                part_path.unlink(missing_ok=True)
            record.status = "failed"
            record.error = str(exc)
            return record, None


class MediaProcessor:
    """Replace remote article media with local links when downloads succeed."""

    def __init__(self, downloader: MediaDownloader) -> None:
        self.downloader = downloader

    @staticmethod
    def _source_url(tag: Tag) -> str:
        for attribute in ("data-src", "data-original", "src"):
            value = tag.get(attribute)
            if value and str(value).strip():
                return str(value).strip()
        return ""

    def process(
        self,
        content_html: str,
        *,
        article_url: str,
        cover_url: str,
    ) -> tuple[str, list[AssetRecord], AssetRecord | None, list[str]]:
        soup = BeautifulSoup(content_html, "html.parser")
        for unwanted in soup.find_all(["script", "style", "noscript"]):
            unwanted.decompose()

        assets: list[AssetRecord] = []
        warnings: list[str] = []
        cache: dict[str, tuple[AssetRecord, Path | None]] = {}

        def download_cached(
            remote_url: str, *, kind: str, stem: str
        ) -> tuple[AssetRecord, Path | None]:
            absolute = urljoin(article_url, remote_url)
            if absolute in cache:
                cached_record, path = cache[absolute]
                cloned = AssetRecord(
                    kind=kind,
                    source_url=cached_record.source_url,
                    local_path=cached_record.local_path,
                    status=cached_record.status,
                    error=cached_record.error,
                    content_type=cached_record.content_type,
                )
                return cloned, path
            record, path = self.downloader.download(
                absolute, kind=kind, stem=stem, referer=article_url
            )
            cache[absolute] = (record, path)
            return record, path

        cover_record: AssetRecord | None = None
        if cover_url:
            cover_record, _ = download_cached(
                cover_url, kind="cover", stem="cover"
            )
            if cover_record.status != "success":
                warnings.append(f"封面下载失败: {cover_record.error}")

        image_index = 0
        for image in soup.find_all("img"):
            if not isinstance(image, Tag):
                continue
            source = self._source_url(image)
            if not source:
                continue
            image_index += 1
            if source.startswith(("data:", "blob:")):
                warnings.append(f"第 {image_index} 张图片为内嵌 data/blob 资源，已保留原地址")
                continue
            record, path = download_cached(
                source, kind="image", stem=f"image-{image_index:03d}"
            )
            assets.append(record)
            if record.status == "success" and record.local_path:
                image["src"] = record.local_path
                for attribute in ("data-src", "data-original", "srcset"):
                    if image.has_attr(attribute):
                        del image[attribute]
            else:
                image["src"] = urljoin(article_url, source)
                for attribute in ("data-src", "data-original", "srcset"):
                    if image.has_attr(attribute):
                        del image[attribute]
                warnings.append(
                    f"第 {image_index} 张图片下载失败，保留远程链接: {record.error}"
                )

        for media_kind, tag_name in (("video", "video"), ("audio", "audio")):
            for index, media in enumerate(soup.find_all(tag_name), start=1):
                if not isinstance(media, Tag):
                    continue
                source = str(media.get("src", "") or "").strip()
                if not source:
                    child_source = media.find("source", src=True)
                    if isinstance(child_source, Tag):
                        source = str(child_source.get("src", "") or "").strip()
                if source and not source.startswith(("data:", "blob:")):
                    record, _ = download_cached(
                        source, kind=media_kind, stem=f"{media_kind}-{index:03d}"
                    )
                    assets.append(record)
                    if record.status == "success" and record.local_path:
                        label = "视频" if media_kind == "video" else "音频"
                        replacement = soup.new_tag("p")
                        link = soup.new_tag("a", href=record.local_path)
                        link.string = label
                        replacement.append(link)
                        media.replace_with(replacement)
                        continue
                    warnings.append(
                        f"第 {index} 个{media_kind}下载失败，保留远程链接: {record.error}"
                    )
                    remote = urljoin(article_url, source)
                else:
                    remote = ""
                    iframe = media.find("iframe", src=True)
                    if isinstance(iframe, Tag):
                        remote = urljoin(article_url, str(iframe.get("src", "")))
                    warnings.append(
                        f"第 {index} 个{media_kind}没有可直接下载的地址，已保留在线入口"
                    )
                if remote:
                    replacement = soup.new_tag("p")
                    link = soup.new_tag("a", href=remote)
                    link.string = "视频（在线查看）" if media_kind == "video" else "音频（在线查看）"
                    replacement.append(link)
                    media.replace_with(replacement)

        iframe_index = 0
        for iframe in soup.find_all("iframe", src=True):
            if not isinstance(iframe, Tag):
                continue
            iframe_index += 1
            remote = urljoin(article_url, str(iframe.get("src", "")))
            if remote.startswith(("data:", "blob:")):
                warnings.append(f"第 {iframe_index} 个嵌入内容没有可保存的远程地址")
                continue
            warnings.append(f"嵌入内容无法离线保存，已保留在线入口: {remote}")
            replacement = soup.new_tag("p")
            link = soup.new_tag("a", href=remote)
            link.string = "嵌入内容（在线查看）"
            replacement.append(link)
            iframe.replace_with(replacement)

        markdown_text = markdownify(
            str(soup),
            heading_style="ATX",
            bullets="-",
            strip=["script", "style"],
        )
        markdown_text = re.sub(r"\n{3,}", "\n\n", markdown_text).strip()
        return markdown_text, assets, cover_record, warnings
