"""Batch orchestration for article persistence and failure isolation."""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from collections.abc import Callable, Sequence
from typing import Any

from .browser.cdp import CDPConnection
from .channels_crypto import decrypt_channels_file, parse_decode_key
from .config import ChannelsConfig, DouyinConfig, WechatConfig, YoutubeConfig
from .errors import AuthRequiredError, CrawlerError, InputError, StoreConflict
from .media import MediaDownloader, MediaProcessor
from .models import (
    AccountRef,
    ArticleDocument,
    ArticleRef,
    CrawlItemResult,
    AssetRecord,
    CrawlStatus,
    CrawlSummary,
    NoteDocument,
    VideoDocument,
)
from .platforms.base import ArticlePayload
from .platforms.douyin import (
    DouyinAdapter,
    DouyinNotePayload,
    DouyinPlayTrack,
    DouyinProfileAdapter,
    DouyinProfileListing,
    DouyinVideoPayload,
    canonical_douyin_note_url,
    canonical_douyin_video_url,
    parse_douyin_url,
)
from .platforms.douyin_ytdlp import (
    DouyinYtDlpAdapter,
    DouyinYtDlpDownloader,
    DouyinYtDlpInfo,
    remove_cookie_file,
    write_douyin_cookie_file,
)
from .platforms.wechat import WechatAdapter, parse_wechat_url
from .platforms.wechat_channels import ChannelsVideoPayload
from .platforms.youtube import YoutubeAdapter, YoutubeMediaDownloader, YoutubeVideoInfo
from .storage import ArticleStore, VideoStore
from .utils import article_external_id, canonicalize_url
from .video import FFmpegConverter

logger = logging.getLogger(__name__)


class WechatCrawler:
    def __init__(
        self,
        *,
        page: CDPConnection,
        adapter: WechatAdapter,
        store: ArticleStore,
        config: WechatConfig,
        non_interactive: bool = False,
        input_fn: Callable[[str], str] = input,
        output_fn: Callable[[str], None] = print,
    ) -> None:
        self.page = page
        self.adapter = adapter
        self.store = store
        self.config = config
        self.non_interactive = non_interactive
        self.input_fn = input_fn
        self.output_fn = output_fn

    def _retry_auth(self, operation: Callable[[], Any], description: str) -> Any:
        for attempt in range(1, 4):
            try:
                return operation()
            except AuthRequiredError:
                if self.non_interactive:
                    raise
                self.output_fn(
                    f"{description}需要登录或人工验证。请在打开的 Chrome 中完成操作后回车重试"
                    f"（{attempt}/3）"
                )
                self.input_fn("")
        raise AuthRequiredError(f"{description}登录验证后仍无法访问")

    def _provisional_article(self, url: str) -> tuple[ArticleRef, str]:
        info = parse_wechat_url(url)
        if info.kind != "article":
            raise InputError(f"单篇抓取命令需要文章 URL，而不是公众号主页 URL: {url}")
        canonical = canonicalize_url(url)
        external_id = article_external_id(
            biz=info.biz, mid=info.mid, idx=info.idx, sn=info.sn, canonical_url=canonical
        )
        return (
            ArticleRef(
                external_id=external_id,
                title="待抓取文章",
                url=url,
                canonical_url=canonical,
            ),
            info.url,
        )

    def _download_and_store(
        self,
        account: AccountRef,
        payload: ArticlePayload,
        *,
        force: bool,
    ) -> CrawlItemResult:
        article = payload.article
        existing = self.store.find_existing(account, article)
        if existing is not None and not force:
            return CrawlItemResult(
                status=CrawlStatus.SKIPPED,
                title=article.title,
                url=article.url,
                path=str(existing),
            )

        try:
            cookies = self.page.cookies()
            user_agent = str(self.page.evaluate("navigator.userAgent") or "")
        except Exception as exc:
            raise CrawlerError(f"读取浏览器会话信息失败: {exc}") from exc

        target_dir = existing if force and existing is not None else None
        with self.store.stage(account, article, final_dir=target_dir) as staged:
            downloader = MediaDownloader(
                cookies=cookies,
                user_agent=user_agent,
                assets_dir=staged.assets_dir,
                timeout=self.config.asset_timeout_seconds,
                max_bytes=self.config.max_asset_bytes,
            )
            processor = MediaProcessor(downloader)
            markdown_body, assets, cover_asset, media_warnings = processor.process(
                payload.content_html,
                article_url=article.url,
                cover_url=payload.cover_url,
            )
            warnings = list(payload.warnings) + media_warnings
            document = ArticleDocument(
                account=account,
                article=article,
                markdown_body=markdown_body,
                assets=assets,
                cover_asset=cover_asset,
                warnings=warnings,
            )
            try:
                final_dir = staged.commit(document, force=force)
            except StoreConflict:
                existing = self.store.find_existing(account, article)
                if existing is not None and not force:
                    return CrawlItemResult(
                        status=CrawlStatus.SKIPPED,
                        title=article.title,
                        url=article.url,
                        path=str(existing),
                    )
                raise
        return CrawlItemResult(
            status=CrawlStatus.SUCCESS,
            title=article.title,
            url=article.url,
            path=str(final_dir),
            warnings=warnings,
        )

    def crawl_articles(self, urls: Sequence[str], *, force: bool = False) -> CrawlSummary:
        summary = CrawlSummary()
        for index, url in enumerate(urls):
            try:
                provisional, normalized_url = self._provisional_article(url)

                def resolve() -> AccountRef:
                    return self.adapter.resolve_account(normalized_url)

                account = self._retry_auth(resolve, "解析文章账号")
                existing = self.store.find_existing(account, provisional)
                if existing is not None and not force:
                    summary.results.append(
                        CrawlItemResult(
                            status=CrawlStatus.SKIPPED,
                            title=self.store.article_title_at(existing) or provisional.title,
                            url=url,
                            path=str(existing),
                        )
                    )
                    continue

                def fetch() -> ArticlePayload:
                    return self.adapter.fetch_article(account, provisional)

                payload = self._retry_auth(fetch, "抓取文章")
                result = self._download_and_store(account, payload, force=force)
                summary.results.append(result)
            except Exception as exc:
                logger.exception("抓取文章失败: %s", url)
                summary.results.append(
                    CrawlItemResult(
                        status=CrawlStatus.FAILED,
                        title=url,
                        url=url,
                        error=str(exc),
                    )
                )
            if index < len(urls) - 1 and self.config.request_interval_seconds > 0:
                time.sleep(self.config.request_interval_seconds)
        return summary

    def crawl_accounts(
        self,
        sources: Sequence[tuple[str, str]],
        *,
        limit: int,
        force: bool = False,
    ) -> CrawlSummary:
        summary = CrawlSummary()
        for source_index, (url, name_hint) in enumerate(sources):
            try:
                def resolve() -> AccountRef:
                    return self.adapter.resolve_account(url, name_hint=name_hint)

                account = self._retry_auth(resolve, "解析公众号")

                def list_history() -> list[ArticleRef]:
                    return self.adapter.list_articles(account, limit=limit)

                articles = self._retry_auth(list_history, "读取公众号历史列表")
            except Exception as exc:
                logger.exception("读取公众号失败: %s", url)
                summary.results.append(
                    CrawlItemResult(
                        status=CrawlStatus.FAILED,
                        title=name_hint or url,
                        url=url,
                        error=str(exc),
                    )
                )
                continue

            for article_index, article in enumerate(articles[:limit]):
                try:
                    existing = self.store.find_existing(account, article)
                    if existing is not None and not force:
                        summary.results.append(
                            CrawlItemResult(
                                status=CrawlStatus.SKIPPED,
                                title=article.title,
                                url=article.url,
                                path=str(existing),
                            )
                        )
                    else:
                        def fetch() -> ArticlePayload:
                            return self.adapter.fetch_article(account, article)

                        payload = self._retry_auth(fetch, f"抓取《{article.title}》")
                        summary.results.append(
                            self._download_and_store(account, payload, force=force)
                        )
                except Exception as exc:
                    logger.exception("抓取公众号文章失败: %s", article.url)
                    summary.results.append(
                        CrawlItemResult(
                            status=CrawlStatus.FAILED,
                            title=article.title,
                            url=article.url,
                            error=str(exc),
                        )
                    )
                if (
                    article_index < len(articles[:limit]) - 1
                    and self.config.request_interval_seconds > 0
                ):
                    time.sleep(self.config.request_interval_seconds)
            if source_index < len(sources) - 1 and self.config.request_interval_seconds > 0:
                time.sleep(self.config.request_interval_seconds)
        return summary


class DouyinCrawler:
    """Download and persist individual Douyin videos."""

    def __init__(
        self,
        *,
        page: CDPConnection,
        adapter: DouyinAdapter,
        store: VideoStore,
        config: DouyinConfig,
        profile_adapter: DouyinProfileAdapter | None = None,
        yt_dlp_adapter: DouyinYtDlpAdapter | None = None,
        yt_dlp_downloader: DouyinYtDlpDownloader | None = None,
        non_interactive: bool = False,
        input_fn: Callable[[str], str] = input,
        output_fn: Callable[[str], None] = print,
    ) -> None:
        self.page = page
        self.adapter = adapter
        self.store = store
        self.config = config
        self.profile_adapter = profile_adapter or DouyinProfileAdapter(
            page,
            load_timeout=config.page_timeout_seconds,
        )
        self.yt_dlp_adapter = yt_dlp_adapter
        self.yt_dlp_downloader = yt_dlp_downloader
        if config.use_ytdlp and self.yt_dlp_adapter is None:
            self.yt_dlp_adapter = DouyinYtDlpAdapter(
                yt_dlp_path=config.yt_dlp_path,
                timeout=config.asset_timeout_seconds,
            )
        if config.use_ytdlp and self.yt_dlp_downloader is None:
            self.yt_dlp_downloader = DouyinYtDlpDownloader(
                yt_dlp_path=config.yt_dlp_path,
                ffmpeg_path=config.ffmpeg_path,
                format_selector=config.yt_dlp_format,
                timeout=config.transcode_timeout_seconds,
                max_bytes=config.max_asset_bytes,
            )
        self.non_interactive = non_interactive
        self.input_fn = input_fn
        self.output_fn = output_fn

    def _retry_auth(self, operation: Callable[[], Any], description: str) -> Any:
        for attempt in range(1, 4):
            try:
                return operation()
            except AuthRequiredError:
                if self.non_interactive:
                    raise
                self.output_fn(
                    f"{description}需要登录或人工验证。请在打开的 Chrome 中完成操作后回车重试"
                    f"（{attempt}/3）"
                )
                self.input_fn("")
        raise AuthRequiredError(f"{description}登录验证后仍无法访问")

    @staticmethod
    def _track_rank(track: DouyinPlayTrack) -> tuple[int, int, int, int, int]:
        mp4 = int(track.video_format == "mp4")
        h264 = int(not track.is_h265)
        resolution = track.width * track.height
        return (mp4, h264, resolution, track.bitrate, track.data_size)

    def _ordered_tracks(self, payload: DouyinVideoPayload) -> list[DouyinPlayTrack]:
        tracks = list(payload.play_auth.tracks)
        if not tracks and payload.video_urls:
            tracks = [DouyinPlayTrack(urls=payload.video_urls)]
        # Douyin's MP4 entries are muxed video+audio. DASH entries in videoList
        # are video-only tracks, so never fall back to them just because a
        # transient CDN error occurred: that would silently save a silent file.
        muxed = [track for track in tracks if track.video_format == "mp4"]
        if muxed:
            tracks = muxed
        return sorted(tracks, key=self._track_rank, reverse=True)

    def _skip_existing_by_id(self, video_id: str, *, url: str) -> CrawlItemResult | None:
        existing = self.store.find_existing_by_id(video_id, platform="douyin")
        if existing is None:
            return None
        return CrawlItemResult(
            status=CrawlStatus.SKIPPED,
            title=(
                self.store.video_title_at(existing)
                or self.store.note_title_at(existing)
                or f"抖音作品 {video_id}"
            ),
            url=url,
            path=str(existing),
        )

    def _resolve_and_refresh_video_page(self, url: str) -> tuple[str, str, str]:
        info = parse_douyin_url(url)
        if info.kind == "note" and info.aweme_id:
            return canonical_douyin_note_url(info.aweme_id), info.aweme_id, "note"
        aweme_id = info.aweme_id
        target_url = (
            canonical_douyin_video_url(aweme_id) if aweme_id else info.url
        )

        existing = self._skip_existing_by_id(aweme_id, url=url) if aweme_id else None
        if existing is not None:
            return target_url, aweme_id, "video" if aweme_id else "short"

        self.page.navigate(target_url)
        try:
            self.page.wait_document_ready(timeout=self.config.page_timeout_seconds)
        except Exception:
            pass
        current_url = ""
        current_url_fn = getattr(self.page, "current_url", None)
        if callable(current_url_fn):
            try:
                current_url = str(current_url_fn() or "")
            except Exception:
                current_url = ""
        note_match = re.search(r"/note/([0-9]+)", current_url)
        video_match = re.search(r"/video/([0-9]+)", current_url)
        if note_match:
            aweme_id = note_match.group(1)
            return canonical_douyin_note_url(aweme_id), aweme_id, "note"
        if video_match:
            aweme_id = video_match.group(1)
        if not aweme_id:
            raise CrawlerError("无法从抖音短链接解析作品 ID")
        return canonical_douyin_video_url(aweme_id), aweme_id, "video"

    @staticmethod
    def _probe_track(probe: Any) -> dict[str, Any]:
        video_stream = next(
            (
                stream
                for stream in probe.streams
                if stream.get("codec_type") == "video"
            ),
            {},
        )
        audio_stream = next(
            (
                stream
                for stream in probe.streams
                if stream.get("codec_type") == "audio"
            ),
            {},
        )
        return {
            "video_codec": str(video_stream.get("codec_name") or ""),
            "audio_codec": str(audio_stream.get("codec_name") or ""),
            "width": int(video_stream.get("width") or 0),
            "height": int(video_stream.get("height") or 0),
            "duration": video_stream.get("duration") or audio_stream.get("duration"),
        }

    def _store_ytdlp_info(
        self,
        info: DouyinYtDlpInfo,
        *,
        cookie_file: Path,
        cookies: list[dict[str, Any]],
        force: bool,
    ) -> CrawlItemResult:
        video = info.video
        existing = self.store.find_existing(info.account, video)
        if existing is not None and not force:
            return CrawlItemResult(
                status=CrawlStatus.SKIPPED,
                title=video.title,
                url=video.url,
                path=str(existing),
            )
        if self.yt_dlp_downloader is None:
            raise CrawlerError("抖音 yt-dlp 下载器未初始化")

        try:
            user_agent = str(self.page.evaluate("navigator.userAgent") or "")
        except Exception:
            user_agent = (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/143.0.0.0 Safari/537.36"
            )

        target_dir = existing if force and existing is not None else None
        with self.store.stage(info.account, video, final_dir=target_dir) as staged:
            source_path = self.yt_dlp_downloader.download(
                video,
                cookie_file,
                staged.staging_dir,
            )
            converter = FFmpegConverter(
                ffmpeg_path=self.config.ffmpeg_path,
                ffprobe_path=self.config.ffprobe_path,
                timeout=self.config.transcode_timeout_seconds,
            )
            output_path = staged.staging_dir / "video.mp4"
            probe = converter.to_mp4(source_path, output_path)
            if source_path != output_path:
                source_path.unlink(missing_ok=True)

            warnings: list[str] = []
            if not probe.has_audio:
                warnings.append("视频转换结果不包含音轨")
            selected_track = self._probe_track(probe)
            selected_track["format_selector"] = self.config.yt_dlp_format
            video_asset = AssetRecord(
                kind="video",
                source_url=video.url,
                local_path="video.mp4",
                status="success",
                content_type="video/mp4",
            )
            assets = [video_asset]
            if video.cover_url:
                cover_downloader = MediaDownloader(
                    cookies=cookies,
                    user_agent=user_agent,
                    assets_dir=staged.staging_dir,
                    timeout=self.config.asset_timeout_seconds,
                    max_bytes=self.config.max_asset_bytes,
                )
                cover_downloader.session.headers.update(
                    {
                        "Referer": video.url,
                        "Origin": "https://www.douyin.com",
                    }
                )
                cover_record, _ = cover_downloader.download(
                    video.cover_url,
                    kind="cover",
                    stem="cover",
                    referer=video.url,
                    local_path_prefix="",
                )
                assets.append(cover_record)
                if cover_record.status != "success":
                    warnings.append(f"封面下载失败: {cover_record.error}")

            document = VideoDocument(
                account=info.account,
                video=video,
                assets=assets,
                warnings=warnings,
                download_backend="yt-dlp+ffmpeg",
                selected_track=selected_track,
            )
            try:
                final_dir = staged.commit(document, force=force)
            except StoreConflict:
                existing = self.store.find_existing(info.account, video)
                if existing is not None and not force:
                    return CrawlItemResult(
                        status=CrawlStatus.SKIPPED,
                        title=video.title,
                        url=video.url,
                        path=str(existing),
                    )
                raise
        return CrawlItemResult(
            status=CrawlStatus.SUCCESS,
            title=video.title,
            url=video.url,
            path=str(final_dir),
            warnings=warnings,
        )

    def _download_with_ytdlp(self, url: str, *, force: bool) -> CrawlItemResult:
        if self.yt_dlp_adapter is None:
            raise CrawlerError("抖音 yt-dlp 提取器未初始化")
        canonical_url, aweme_id, content_kind = self._resolve_and_refresh_video_page(url)
        existing = self._skip_existing_by_id(aweme_id, url=canonical_url)
        if existing is not None and not force:
            return existing

        if content_kind == "note":
            payload = self._retry_auth(
                lambda: self._fetch_content_payload(canonical_url),
                "解析抖音图文",
            )
            if isinstance(payload, DouyinNotePayload):
                return self._download_note_and_store(payload, force=force)
            return self._download_and_store(payload, force=force)

        cookies = self.page.cookies()
        cookie_file = write_douyin_cookie_file(cookies)
        try:
            info = self.yt_dlp_adapter.fetch_video(canonical_url, cookie_file)
            existing = self.store.find_existing(info.account, info.video)
            if existing is not None and not force:
                return CrawlItemResult(
                    status=CrawlStatus.SKIPPED,
                    title=info.video.title,
                    url=info.video.url,
                    path=str(existing),
                )
            return self._store_ytdlp_info(
                info,
                cookie_file=cookie_file,
                cookies=cookies,
                force=force,
            )
        finally:
            remove_cookie_file(cookie_file)

    def _fetch_content_payload(self, url: str) -> DouyinVideoPayload | DouyinNotePayload:
        fetch_content = getattr(self.adapter, "fetch_content", None)
        if callable(fetch_content):
            return fetch_content(url)
        return self.adapter.fetch_video(url)

    def _download_video_with_fallback(
        self,
        url: str,
        *,
        force: bool,
        title_hint: str = "",
    ) -> CrawlItemResult:
        url_info = parse_douyin_url(url)
        if url_info.kind == "note":
            payload = self._retry_auth(
                lambda: self._fetch_content_payload(url),
                f"抓取《{title_hint}》" if title_hint else "解析抖音图文",
            )
            if isinstance(payload, DouyinNotePayload):
                return self._download_note_and_store(payload, force=force)
            return self._download_and_store(payload, force=force)

        ytdlp_error: Exception | None = None
        if self.config.use_ytdlp and self.yt_dlp_adapter is not None:
            try:
                return self._download_with_ytdlp(url, force=force)
            except Exception as exc:
                ytdlp_error = exc
                logger.warning("抖音 yt-dlp 下载失败，尝试 CDP 兜底: %s", exc)
                if not self.config.fallback_to_cdp:
                    raise

        try:
            payload = self._retry_auth(
                lambda: self._fetch_content_payload(url),
                f"抓取《{title_hint}》" if title_hint else "解析抖音作品",
            )
            if isinstance(payload, DouyinNotePayload):
                result = self._download_note_and_store(payload, force=force)
            else:
                result = self._download_and_store(payload, force=force)
            if ytdlp_error is not None:
                result.warnings.insert(
                    0,
                    f"yt-dlp 失败，已回退 CDP: {ytdlp_error}",
                )
            return result
        except Exception as cdp_error:
            if ytdlp_error is not None:
                raise CrawlerError(
                    f"yt-dlp 失败: {ytdlp_error}; CDP 兜底失败: {cdp_error}"
                ) from cdp_error
            raise

    def _download_note_and_store(
        self, payload: DouyinNotePayload, *, force: bool
    ) -> CrawlItemResult:
        note = payload.note
        existing = self.store.find_existing_note(payload.account, note)
        if existing is not None and not force:
            return CrawlItemResult(
                status=CrawlStatus.SKIPPED,
                title=note.title,
                url=note.url,
                path=str(existing),
            )

        try:
            cookies = self.page.cookies()
            user_agent = str(self.page.evaluate("navigator.userAgent") or "")
        except Exception as exc:
            raise CrawlerError(f"读取浏览器会话信息失败: {exc}") from exc

        target_dir = existing if force and existing is not None else None
        with self.store.stage_note(
            payload.account, note, final_dir=target_dir
        ) as staged:
            downloader = MediaDownloader(
                cookies=cookies,
                user_agent=user_agent,
                assets_dir=staged.staging_dir,
                timeout=self.config.asset_timeout_seconds,
                max_bytes=self.config.max_asset_bytes,
            )
            downloader.session.headers.update(
                {
                    "Referer": note.url,
                    "Origin": "https://www.douyin.com",
                    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                }
            )

            assets: list[AssetRecord] = []
            warnings = list(payload.warnings)
            succeeded = 0
            for index, image in enumerate(payload.images, start=1):
                record: AssetRecord | None = None
                errors: list[str] = []
                for candidate in image.urls:
                    candidate_record, _ = downloader.download(
                        candidate,
                        kind="image",
                        stem=f"image-{index:03d}",
                        referer=note.url,
                        local_path_prefix="",
                    )
                    if candidate_record.status == "success":
                        record = candidate_record
                        logger.debug(
                            "抖音图文图片: index=%s %sx%s url=%s",
                            index,
                            image.width,
                            image.height,
                            candidate.split("?", 1)[0],
                        )
                        break
                    errors.append(candidate_record.error or "未知下载错误")

                if record is None:
                    failed_url = image.urls[0] if image.urls else ""
                    detail = "; ".join(errors[-3:]) or "没有可用图片地址"
                    record = AssetRecord(
                        kind="image",
                        source_url=failed_url,
                        status="failed",
                        error=detail,
                    )
                    warnings.append(f"第 {index} 张图片下载失败: {detail}")
                else:
                    succeeded += 1
                assets.append(record)

            if succeeded == 0:
                raise CrawlerError("抖音图文图片全部下载失败")

            document = NoteDocument(
                account=payload.account,
                note=note,
                assets=assets,
                warnings=warnings,
                download_backend="douyin-note",
            )
            try:
                final_dir = staged.commit(document, force=force)
            except StoreConflict:
                existing = self.store.find_existing_note(payload.account, note)
                if existing is not None and not force:
                    return CrawlItemResult(
                        status=CrawlStatus.SKIPPED,
                        title=note.title,
                        url=note.url,
                        path=str(existing),
                    )
                raise
        return CrawlItemResult(
            status=CrawlStatus.SUCCESS,
            title=note.title,
            url=note.url,
            path=str(final_dir),
            warnings=warnings,
        )

    def _download_and_store(
        self, payload: DouyinVideoPayload, *, force: bool
    ) -> CrawlItemResult:
        video = payload.video
        existing = self.store.find_existing(payload.account, video)
        if existing is not None and not force:
            return CrawlItemResult(
                status=CrawlStatus.SKIPPED,
                title=video.title,
                url=video.url,
                path=str(existing),
            )

        try:
            cookies = self.page.cookies()
            user_agent = str(self.page.evaluate("navigator.userAgent") or "")
        except Exception as exc:
            raise CrawlerError(f"读取浏览器会话信息失败: {exc}") from exc

        target_dir = existing if force and existing is not None else None
        with self.store.stage(payload.account, video, final_dir=target_dir) as staged:
            downloader = MediaDownloader(
                cookies=cookies,
                user_agent=user_agent,
                assets_dir=staged.staging_dir,
                timeout=self.config.asset_timeout_seconds,
                max_bytes=self.config.max_asset_bytes,
            )
            downloader.session.headers.update(
                {
                    "Referer": video.url,
                    "Origin": "https://www.douyin.com",
                    "Accept": "*/*",
                }
            )
            source_path = None
            selected_track: DouyinPlayTrack | None = None
            selected_url = ""
            errors: list[str] = []
            for track in self._ordered_tracks(payload):
                for candidate in track.candidates:
                    record, path = downloader.download(
                        candidate,
                        kind="video",
                        stem="video-source",
                        referer=video.url,
                        local_path_prefix="",
                    )
                    logger.debug(
                        "抖音视频候选: format=%s %sx%s url=%s status=%s error=%s",
                        track.video_format,
                        track.width,
                        track.height,
                        candidate.split("?", 1)[0],
                        record.status,
                        record.error or "",
                    )
                    if record.status == "success" and path is not None:
                        source_path = path
                        selected_track = track
                        selected_url = candidate
                        break
                    errors.append(record.error or "未知下载错误")
                if source_path is not None:
                    break
            if source_path is None:
                detail = errors[-3:] if errors else ["没有可用播放地址"]
                raise CrawlerError("抖音视频下载失败: " + "; ".join(detail))

            if selected_track is None:
                selected_track = self._ordered_tracks(payload)[0]
            converter = FFmpegConverter(
                ffmpeg_path=self.config.ffmpeg_path,
                ffprobe_path=self.config.ffprobe_path,
                timeout=self.config.transcode_timeout_seconds,
            )
            output_path = staged.staging_dir / "video.mp4"
            probe = converter.to_mp4(source_path, output_path)
            if source_path != output_path:
                source_path.unlink(missing_ok=True)

            warnings = list(payload.warnings)
            if not probe.has_audio:
                warnings.append("视频转换结果不包含音轨")
            video_asset = AssetRecord(
                kind="video",
                source_url=selected_url,
                local_path="video.mp4",
                status="success",
                content_type="video/mp4",
            )
            assets = [video_asset]
            if video.cover_url:
                cover_record, _ = downloader.download(
                    video.cover_url,
                    kind="cover",
                    stem="cover",
                    referer=video.url,
                    local_path_prefix="",
                )
                assets.append(cover_record)
                if cover_record.status != "success":
                    warnings.append(f"封面下载失败: {cover_record.error}")

            document = VideoDocument(
                account=payload.account,
                video=video,
                assets=assets,
                warnings=warnings,
                play_auth_source=payload.play_auth.source,
                download_backend="douyin-player",
                selected_track={
                    "video_format": selected_track.video_format,
                    "width": selected_track.width,
                    "height": selected_track.height,
                    "bitrate": selected_track.bitrate,
                    "data_size": selected_track.data_size,
                    "is_h265": selected_track.is_h265,
                    "gear_name": selected_track.gear_name,
                },
            )
            try:
                final_dir = staged.commit(document, force=force)
            except StoreConflict:
                existing = self.store.find_existing(payload.account, video)
                if existing is not None and not force:
                    return CrawlItemResult(
                        status=CrawlStatus.SKIPPED,
                        title=video.title,
                        url=video.url,
                        path=str(existing),
                    )
                raise
        return CrawlItemResult(
            status=CrawlStatus.SUCCESS,
            title=video.title,
            url=video.url,
            path=str(final_dir),
            warnings=warnings,
        )

    def crawl_videos(self, urls: Sequence[str], *, force: bool = False) -> CrawlSummary:
        summary = CrawlSummary()
        for index, url in enumerate(urls):
            try:
                summary.results.append(
                    self._download_video_with_fallback(url, force=force)
                )
            except Exception as exc:
                logger.exception("下载抖音视频失败: %s", url)
                summary.results.append(
                    CrawlItemResult(
                        status=CrawlStatus.FAILED,
                        title=url,
                        url=url,
                        error=str(exc),
                    )
                )
            if index < len(urls) - 1 and self.config.request_interval_seconds > 0:
                time.sleep(self.config.request_interval_seconds)
        return summary

    def crawl_profile(
        self,
        profile_url: str,
        *,
        name_hint: str = "",
        limit: int = 10,
        force: bool = False,
    ) -> CrawlSummary:
        summary = CrawlSummary()

        def discover() -> DouyinProfileListing:
            return self.profile_adapter.list_recent_items(
                profile_url,
                limit=limit,
                name_hint=name_hint,
            )

        try:
            listing = self._retry_auth(discover, "读取抖音主页作品")
        except Exception as exc:
            logger.exception("读取抖音主页失败: %s", profile_url)
            summary.results.append(
                CrawlItemResult(
                    status=CrawlStatus.FAILED,
                    title=name_hint or profile_url,
                    url=profile_url,
                    error=str(exc),
                )
            )
            return summary

        for index, item in enumerate(listing.items[:limit]):
            try:
                existing = self.store.find_existing_by_id(item.aweme_id)
                if existing is not None and not force:
                    summary.results.append(
                        CrawlItemResult(
                            status=CrawlStatus.SKIPPED,
                            title=(
                                self.store.video_title_at(existing)
                                or item.title
                                or f"抖音视频 {item.aweme_id}"
                            ),
                            url=item.url,
                            path=str(existing),
                        )
                    )
                else:
                    summary.results.append(
                        self._download_video_with_fallback(
                            item.url,
                            force=force,
                            title_hint=item.title or item.aweme_id,
                        )
                    )
            except Exception as exc:
                logger.exception("同步抖音主页作品失败: %s", item.url)
                summary.results.append(
                    CrawlItemResult(
                        status=CrawlStatus.FAILED,
                        title=item.title or item.aweme_id,
                        url=item.url,
                        error=str(exc),
                    )
                )
            if index < len(listing.items[:limit]) - 1 and self.config.request_interval_seconds > 0:
                time.sleep(self.config.request_interval_seconds)
        return summary

    def crawl_profiles(
        self,
        sources: Sequence[tuple[str, str, int]],
        *,
        force: bool = False,
    ) -> CrawlSummary:
        summary = CrawlSummary()
        for index, (name, url, limit) in enumerate(sources):
            profile_summary = self.crawl_profile(
                url,
                name_hint=name,
                limit=limit,
                force=force,
            )
            summary.results.extend(profile_summary.results)
            if index < len(sources) - 1 and self.config.request_interval_seconds > 0:
                time.sleep(self.config.request_interval_seconds)
        return summary

class WechatChannelsCrawler:
    """Download and persist individual WeChat Channels (视频号) videos."""

    def __init__(
        self,
        *,
        page: CDPConnection,
        adapter: Any,
        store: VideoStore,
        config: ChannelsConfig,
        non_interactive: bool = False,
        input_fn: Callable[[str], str] = input,
        output_fn: Callable[[str], None] = print,
    ) -> None:
        self.page = page
        self.adapter = adapter
        self.store = store
        self.config = config
        self.non_interactive = non_interactive
        self.input_fn = input_fn
        self.output_fn = output_fn

    def _retry_auth(self, operation: Callable[[], Any], description: str) -> Any:
        for attempt in range(1, 4):
            try:
                return operation()
            except AuthRequiredError:
                if self.non_interactive:
                    raise
                self.output_fn(
                    f"{description}需要登录或人工验证。请在打开的 Chrome 中完成操作后回车重试"
                    f"（{attempt}/3）"
                )
                self.input_fn("")
        raise AuthRequiredError(f"{description}登录验证后仍无法访问")

    def _download_and_store(
        self, payload: ChannelsVideoPayload, *, force: bool
    ) -> CrawlItemResult:
        video = payload.video
        existing = self.store.find_existing_by_id(
            video.external_id, platform="wechat_channels"
        )
        if existing is not None and not force:
            return CrawlItemResult(
                status=CrawlStatus.SKIPPED,
                title=video.title,
                url=video.url,
                path=str(existing),
            )

        try:
            cookies = self.page.cookies()
            user_agent = str(self.page.evaluate("navigator.userAgent") or "")
        except Exception:
            cookies = []
            user_agent = (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/143.0.0.0 Safari/537.36"
            )

        target_dir = existing if force and existing is not None else None
        with self.store.stage(payload.account, video, final_dir=target_dir) as staged:
            downloader = MediaDownloader(
                cookies=cookies,
                user_agent=user_agent,
                assets_dir=staged.staging_dir,
                timeout=self.config.asset_timeout_seconds,
                max_bytes=self.config.max_asset_bytes,
            )
            downloader.session.headers.update(
                {
                    "Referer": video.url,
                    "Origin": "https://channels.weixin.qq.com",
                    "Accept": "*/*",
                }
            )
            record, source_path = downloader.download(
                payload.media.url,
                kind="video",
                stem="video-source",
                referer=video.url,
                local_path_prefix="",
            )
            if record.status != "success" or source_path is None:
                raise CrawlerError(f"视频号视频下载失败: {record.error}")

            key = (
                parse_decode_key(payload.media.decode_key)
                if payload.media.decode_key
                else None
            )
            if payload.media.decode_key:
                if key is None:
                    raise CrawlerError("视频号 decodeKey 无效，无法解密视频")
                try:
                    decrypt_channels_file(
                        source_path,
                        key,
                        encrypted_bytes=self.config.decrypt_bytes,
                    )
                except ValueError as exc:
                    raise CrawlerError(f"视频号视频解密失败: {exc}") from exc

            converter = FFmpegConverter(
                ffmpeg_path=self.config.ffmpeg_path,
                ffprobe_path=self.config.ffprobe_path,
                timeout=self.config.transcode_timeout_seconds,
            )
            output_path = staged.staging_dir / "video.mp4"
            probe = converter.to_mp4(source_path, output_path)
            if source_path != output_path:
                source_path.unlink(missing_ok=True)

            warnings = list(payload.warnings)
            if not probe.has_audio:
                warnings.append("视频转换结果不包含音轨")

            video_asset = AssetRecord(
                kind="video",
                source_url=payload.media.url,
                local_path="video.mp4",
                status="success",
                content_type="video/mp4",
            )
            assets = [video_asset]
            if video.cover_url:
                cover_record, _ = downloader.download(
                    video.cover_url,
                    kind="cover",
                    stem="cover",
                    referer=video.url,
                    local_path_prefix="",
                )
                assets.append(cover_record)
                if cover_record.status != "success":
                    warnings.append(f"封面下载失败: {cover_record.error}")

            document = VideoDocument(
                account=payload.account,
                video=video,
                assets=assets,
                warnings=warnings,
                play_auth_source="channels-feed-api",
                download_backend="wechat-channels+ffmpeg",
                selected_track={
                    "width": payload.media.width,
                    "height": payload.media.height,
                    "file_size": payload.media.file_size,
                    "duration": payload.media.duration_seconds,
                    "encrypted": key is not None,
                    "decrypt_bytes": (
                        self.config.decrypt_bytes if key is not None else 0
                    ),
                },
            )
            try:
                final_dir = staged.commit(document, force=force)
            except StoreConflict:
                existing = self.store.find_existing(payload.account, video)
                if existing is not None and not force:
                    return CrawlItemResult(
                        status=CrawlStatus.SKIPPED,
                        title=video.title,
                        url=video.url,
                        path=str(existing),
                    )
                raise
        return CrawlItemResult(
            status=CrawlStatus.SUCCESS,
            title=video.title,
            url=video.url,
            path=str(final_dir),
            warnings=warnings,
        )

    def crawl_videos(self, urls: Sequence[str], *, force: bool = False) -> CrawlSummary:
        summary = CrawlSummary()
        for index, url in enumerate(urls):
            try:
                payload = self._retry_auth(
                    lambda: self.adapter.fetch_video(url),
                    "解析视频号视频",
                )
                summary.results.append(self._download_and_store(payload, force=force))
            except Exception as exc:
                logger.exception("下载视频号视频失败: %s", url)
                summary.results.append(
                    CrawlItemResult(
                        status=CrawlStatus.FAILED,
                        title=url,
                        url=url,
                        error=str(exc),
                    )
                )
            if index < len(urls) - 1 and self.config.request_interval_seconds > 0:
                time.sleep(self.config.request_interval_seconds)
        return summary


class YoutubeCrawler:
    """Download and persist individual YouTube videos."""

    def __init__(
        self,
        *,
        adapter: YoutubeAdapter,
        store: VideoStore,
        config: YoutubeConfig,
        output_fn: Callable[[str], None] = print,
    ) -> None:
        self.adapter = adapter
        self.store = store
        self.config = config
        self.output_fn = output_fn

    @staticmethod
    def _selected_track(probe: Any) -> dict[str, Any]:
        video_stream = next(
            (
                stream
                for stream in probe.streams
                if stream.get("codec_type") == "video"
            ),
            {},
        )
        audio_stream = next(
            (
                stream
                for stream in probe.streams
                if stream.get("codec_type") == "audio"
            ),
            {},
        )
        return {
            "video_codec": str(video_stream.get("codec_name") or ""),
            "audio_codec": str(audio_stream.get("codec_name") or ""),
            "width": int(video_stream.get("width") or 0),
            "height": int(video_stream.get("height") or 0),
            "duration": video_stream.get("duration") or audio_stream.get("duration"),
            "format_selector": "",
        }

    def _download_and_store(
        self, info: YoutubeVideoInfo, *, force: bool
    ) -> CrawlItemResult:
        video = info.video
        existing = self.store.find_existing(info.account, video)
        if existing is not None and not force:
            return CrawlItemResult(
                status=CrawlStatus.SKIPPED,
                title=video.title,
                url=video.url,
                path=str(existing),
            )

        target_dir = existing if force and existing is not None else None
        with self.store.stage(info.account, video, final_dir=target_dir) as staged:
            downloader = YoutubeMediaDownloader(
                yt_dlp_path=self.config.yt_dlp_path,
                ffmpeg_path=self.config.ffmpeg_path,
                format_selector=self.config.format,
                timeout=self.config.download_timeout_seconds,
                max_bytes=self.config.max_asset_bytes,
            )
            source_path = downloader.download(video, staged.staging_dir)
            converter = FFmpegConverter(
                ffmpeg_path=self.config.ffmpeg_path,
                ffprobe_path=self.config.ffprobe_path,
                timeout=self.config.download_timeout_seconds,
            )
            output_path = staged.staging_dir / "video.mp4"
            probe = converter.to_mp4(source_path, output_path)
            if source_path != output_path:
                source_path.unlink(missing_ok=True)

            warnings: list[str] = []
            if not probe.has_audio:
                warnings.append("视频转换结果不包含音轨")
            selected_track = self._selected_track(probe)
            selected_track["format_selector"] = self.config.format
            video_asset = AssetRecord(
                kind="video",
                source_url=video.url,
                local_path="video.mp4",
                status="success",
                content_type="video/mp4",
            )
            assets = [video_asset]

            if video.cover_url:
                thumbnail_downloader = MediaDownloader(
                    user_agent=(
                        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/143.0.0.0 Safari/537.36"
                    ),
                    assets_dir=staged.staging_dir,
                    timeout=self.config.metadata_timeout_seconds,
                    max_bytes=self.config.max_asset_bytes,
                )
                cover_record, _ = thumbnail_downloader.download(
                    video.cover_url,
                    kind="cover",
                    stem="cover",
                    referer=video.url,
                    local_path_prefix="",
                )
                assets.append(cover_record)
                if cover_record.status != "success":
                    warnings.append(f"封面下载失败: {cover_record.error}")

            document = VideoDocument(
                account=info.account,
                video=video,
                assets=assets,
                warnings=warnings,
                download_backend="yt-dlp+ffmpeg",
                selected_track=selected_track,
            )
            try:
                final_dir = staged.commit(document, force=force)
            except StoreConflict:
                existing = self.store.find_existing(info.account, video)
                if existing is not None and not force:
                    return CrawlItemResult(
                        status=CrawlStatus.SKIPPED,
                        title=video.title,
                        url=video.url,
                        path=str(existing),
                    )
                raise
        return CrawlItemResult(
            status=CrawlStatus.SUCCESS,
            title=video.title,
            url=video.url,
            path=str(final_dir),
            warnings=warnings,
        )

    def crawl_videos(self, urls: Sequence[str], *, force: bool = False) -> CrawlSummary:
        summary = CrawlSummary()
        for index, url in enumerate(urls):
            try:
                info = self.adapter.fetch_video(url)
                summary.results.append(
                    self._download_and_store(info, force=force)
                )
            except Exception as exc:
                logger.exception("下载 YouTube 视频失败: %s", url)
                summary.results.append(
                    CrawlItemResult(
                        status=CrawlStatus.FAILED,
                        title=url,
                        url=url,
                        error=str(exc),
                    )
                )
            if index < len(urls) - 1 and self.config.request_interval_seconds > 0:
                time.sleep(self.config.request_interval_seconds)
        return summary
