"""WeChat Channels (微信视频号) single-video adapter built on Chrome CDP."""

from __future__ import annotations

import base64
import binascii
import html
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

from ..browser.cdp import CDPConnection
from ..errors import ArticleParseError, AuthRequiredError, CDPError, InputError
from ..models import AccountRef, VideoRef
from ..utils import parse_published_at, short_hash

_URL_RE = re.compile(
    r"https?://[^\s<>\"'，。；：！？）】》」』、]+", re.IGNORECASE
)
_TRAILING_PUNCTUATION = ".,;:!?)]}，。；：！？）】》」』、"
_CHANNELS_HOSTS = {"channels.weixin.qq.com", "weixin.qq.com", "www.weixin.qq.com"}
_VIDEO_CDN_RE = re.compile(
    r"finder\.video\.qq\.com|stodownload|\.mp4(?:\?|$)", re.IGNORECASE
)
_CHALLENGE_PATTERNS = (
    "扫码登录",
    "微信扫一扫",
    "登录后可见",
    "请使用微信登录",
    "环境异常",
    "安全验证",
    "验证码",
    "访问频繁",
)


@dataclass(frozen=True)
class ChannelsUrlInfo:
    kind: str
    url: str
    object_id: str = ""
    nonce_id: str = ""
    export_id: str = ""
    username: str = ""


@dataclass(frozen=True)
class ChannelsMedia:
    url: str
    decode_key: str = ""
    width: int = 0
    height: int = 0
    file_size: int = 0
    duration_seconds: int | None = None
    cover_url: str = ""

    @property
    def download_url(self) -> str:
        return self.url


@dataclass(frozen=True)
class ChannelsVideoPayload:
    account: AccountRef
    video: VideoRef
    media: ChannelsMedia
    warnings: list[str] = field(default_factory=list)


def extract_channels_url(value: str) -> str:
    match = _URL_RE.search(value or "")
    if match is None:
        raise InputError(f"未找到视频号链接: {value}")
    return match.group(0).rstrip(_TRAILING_PUNCTUATION)


def _query_value(query: dict[str, list[str]], *names: str) -> str:
    for name in names:
        values = query.get(name)
        if values and values[0]:
            return values[0]
    return ""


def _decode_uint64(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if text.isdigit():
        return text
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, binascii.Error):
        return text
    if len(raw) != 8:
        return text
    return str(int.from_bytes(raw, "big"))


def _normalize(parts: Any) -> str:
    return urlunsplit(("https", parts.netloc, parts.path or "/", parts.query, ""))


def parse_channels_url(value: str) -> ChannelsUrlInfo:
    url = extract_channels_url(value)
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() not in {"http", "https"}:
        raise InputError(f"仅支持 http/https 视频号链接: {url}")
    if host not in _CHANNELS_HOSTS:
        raise InputError(f"不是视频号链接: {url}")

    path = parts.path or "/"
    query = parse_qs(parts.query, keep_blank_values=True)

    if host == "channels.weixin.qq.com" and path.rstrip("/") == "/web/pages/feed":
        return ChannelsUrlInfo(
            kind="feed",
            url=_normalize(parts),
            object_id=_decode_uint64(_query_value(query, "oid")),
            nonce_id=_decode_uint64(_query_value(query, "nid")),
            export_id=_query_value(query, "eid"),
            username=_query_value(query, "username"),
        )

    if (
        host == "channels.weixin.qq.com"
        and path.rstrip("/") == "/finder-preview/pages/sph"
    ):
        sph_id = _query_value(query, "id")
        if sph_id:
            return ChannelsUrlInfo(kind="sph", url=_normalize(parts), object_id=sph_id)

    if host in {"weixin.qq.com", "www.weixin.qq.com"}:
        match = re.fullmatch(r"/sph/([A-Za-z0-9_-]+)/?", path)
        if match:
            return ChannelsUrlInfo(
                kind="sph", url=_normalize(parts), object_id=match.group(1)
            )

    raise InputError(f"不是视频号链接: {url}")


def _clean_text(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _nonneg_int(value: object) -> int:
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


def _positive_int(value: object) -> int | None:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _key_text(value: object) -> str:
    if value is None or value == "" or isinstance(value, bool):
        return ""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    return str(value).strip()


def _join_url_token(url: str, token: str) -> str:
    if not token:
        return url
    if token[0] in "&?":
        return url + token
    return url + ("&" if "?" in url else "?") + token


def _media_url(item: dict[str, Any]) -> str:
    url = html.unescape(str(item.get("url") or "")).strip()
    if not url or url.startswith(("data:", "blob:")):
        return ""
    token = html.unescape(str(item.get("urlToken") or "")).strip()
    return _join_url_token(url, token)


def _media_type(item: dict[str, Any]) -> int:
    try:
        return int(item.get("mediaType") or 0)
    except (TypeError, ValueError):
        return 0


def _is_supported_media(item: dict[str, Any]) -> bool:
    return _media_type(item) in {0, 4} and bool(_media_url(item))


def _feed_payload(obj: dict[str, Any], page_url: str) -> ChannelsVideoPayload | None:
    object_desc = obj.get("objectDesc")
    if not isinstance(object_desc, dict):
        return None
    media_list = object_desc.get("media")
    if not isinstance(media_list, list) or not media_list:
        return None

    chosen: dict[str, Any] | None = None
    for item in media_list:
        if isinstance(item, dict) and _is_supported_media(item):
            chosen = item
            break
    if chosen is None:
        return None

    object_id = _clean_text(obj.get("id")) or short_hash(page_url, 16)
    description = _clean_text(object_desc.get("description"))
    title = description or f"视频号视频 {object_id}"
    contact = obj.get("contact")
    contact = contact if isinstance(contact, dict) else {}
    account_name = _clean_text(contact.get("nickname")) or "视频号用户"
    author_id = _clean_text(contact.get("username")) or f"author:{account_name}"

    source_url = str(obj.get("source_url") or "").strip()
    canonical_url = (
        source_url if source_url.startswith(("http://", "https://")) else page_url
    )

    cover_url = _clean_text(chosen.get("coverUrl")) or _clean_text(
        chosen.get("thumbUrl")
    )
    duration = _positive_int(chosen.get("videoPlayLen"))
    decode_key = _key_text(chosen.get("decodeKey"))
    download_url = _media_url(chosen)

    warnings: list[str] = []
    if not decode_key:
        warnings.append("未解析到 decodeKey，视频可能未加密或无法解密")

    video = VideoRef(
        external_id=object_id,
        title=title,
        url=page_url,
        canonical_url=canonical_url,
        published_at=parse_published_at(obj.get("createtime")),
        author=account_name,
        author_id=author_id,
        cover_url=cover_url,
        description=description,
        duration_seconds=duration,
    )
    account = AccountRef(
        platform="wechat_channels",
        name=account_name,
        external_id=author_id,
        source_url=canonical_url,
    )
    media = ChannelsMedia(
        url=download_url,
        decode_key=decode_key,
        width=_nonneg_int(chosen.get("width")),
        height=_nonneg_int(chosen.get("height")),
        file_size=_nonneg_int(chosen.get("fileSize")),
        duration_seconds=duration,
        cover_url=cover_url,
    )
    return ChannelsVideoPayload(
        account=account, video=video, media=media, warnings=warnings
    )


def _shared_video_url(feed_info: dict[str, Any]) -> str:
    def pick(candidate: object) -> str:
        url = html.unescape(str(candidate or "")).strip()
        return url if url and not url.startswith(("data:", "blob:")) else ""

    h264 = feed_info.get("h264VideoInfo")
    if isinstance(h264, dict):
        url = pick(h264.get("videoUrl"))
        if url:
            return url
    url = pick(feed_info.get("videoUrl"))
    if url:
        return url
    h265 = feed_info.get("h265VideoInfo")
    if isinstance(h265, dict):
        url = pick(h265.get("videoUrl"))
        if url:
            return url
    return ""


def _shared_payload(obj: dict[str, Any], page_url: str) -> ChannelsVideoPayload | None:
    feed_info = obj.get("feedInfo")
    if not isinstance(feed_info, dict):
        return None
    url = _shared_video_url(feed_info)
    if not url:
        return None

    author_info = obj.get("authorInfo")
    author_info = author_info if isinstance(author_info, dict) else {}
    nickname = _clean_text(author_info.get("nickname")) or "视频号用户"
    head_img = _clean_text(author_info.get("headImgUrl"))
    author_id = short_hash(head_img or nickname, 16)

    scene_info = obj.get("sceneInfo")
    export_id = ""
    if isinstance(scene_info, dict):
        export_id = _clean_text(scene_info.get("dynamicExportId"))
    object_id = export_id or ("shared_" + short_hash(url, 16))

    description = _clean_text(feed_info.get("description"))
    title = description or f"视频号视频 {short_hash(url, 8)}"
    cover_url = _clean_text(feed_info.get("coverUrl"))

    video = VideoRef(
        external_id=object_id,
        title=title,
        url=page_url,
        canonical_url=page_url,
        published_at=parse_published_at(feed_info.get("createtime")),
        author=nickname,
        author_id=author_id,
        cover_url=cover_url,
        description=description,
    )
    account = AccountRef(
        platform="wechat_channels",
        name=nickname,
        external_id=author_id,
        source_url=page_url,
    )
    media = ChannelsMedia(url=url, cover_url=cover_url)
    return ChannelsVideoPayload(account=account, video=video, media=media)


def extract_payloads_from_json(
    payload: object, *, page_url: str
) -> list[ChannelsVideoPayload]:
    results: list[ChannelsVideoPayload] = []
    seen: set[tuple[str, str]] = set()

    def add(candidate: ChannelsVideoPayload | None) -> None:
        if candidate is None:
            return
        key = (candidate.video.external_id, candidate.media.url)
        if key in seen:
            return
        seen.add(key)
        results.append(candidate)

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("objectDesc"), dict):
                add(_feed_payload(node, page_url))
            if isinstance(node.get("feedInfo"), dict):
                add(_shared_payload(node, page_url))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(payload)
    return results


def _clean_url(value: object, *, base_url: str) -> str:
    text = html.unescape(str(value or "")).strip()
    if not text or text.startswith(("data:", "blob:")):
        return ""
    if text.startswith("//"):
        text = "https:" + text
    absolute = urljoin(base_url, text)
    parts = urlsplit(absolute)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return ""
    return absolute


def _clean_urls(values: object, *, base_url: str) -> list[str]:
    if not isinstance(values, list):
        return []
    result: list[str] = []
    for value in values:
        cleaned = _clean_url(value, base_url=base_url)
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


def _video_url_rank(url: str) -> tuple[int, int]:
    lower = url.lower()
    return (
        0 if "stodownload" in lower else 1,
        0 if lower.endswith(".mp4") or ".mp4?" in lower else 1,
    )


_PAGE_STATE_JS = r"""
(() => {
  const meta = (name) => {
    const node = document.querySelector(
      'meta[property="' + name + '"], meta[name="' + name + '"]'
    );
    return node ? String(node.content || '').trim() : '';
  };
  const urls = [];
  const seen = {};
  const push = (value) => {
    const url = String(value || '').trim();
    if (!url || url.startsWith('blob:') || url.startsWith('data:')) return;
    if (seen[url]) return;
    seen[url] = true;
    urls.push(url);
  };
  document.querySelectorAll('video').forEach((video) => {
    push(video.currentSrc);
    push(video.getAttribute('src'));
    video.querySelectorAll('source').forEach((source) => {
      push(source.getAttribute('src'));
    });
  });
  try {
    performance.getEntriesByType('resource').forEach((entry) => {
      const name = String(entry.name || '');
      if (/finder\.video\.qq\.com|stodownload/.test(name)) push(name);
    });
  } catch (error) {}
  const covers = [];
  const seenCovers = {};
  document.querySelectorAll('video[poster]').forEach((video) => {
    const poster = String(video.getAttribute('poster') || '').trim();
    if (!poster || poster.startsWith('blob:') || poster.startsWith('data:')) return;
    if (seenCovers[poster]) return;
    seenCovers[poster] = true;
    covers.push(poster);
  });
  const decodeKeys = [];
  const seenKeys = {};
  let html = '';
  try { html = document.documentElement.outerHTML || ''; } catch (error) {}
  const patterns = [
    /"decodeKey"\s*:\s*"?(\d+)/g,
    /"decode_key"\s*:\s*"?(\d+)/g
  ];
  patterns.forEach((pattern) => {
    let match;
    while ((match = pattern.exec(html)) !== null) {
      if (!seenKeys[match[1]]) {
        seenKeys[match[1]] = true;
        decodeKeys.push(match[1]);
      }
    }
  });
  const urlPattern = /https?:\/\/finder\.video\.qq\.com[^"'\s<>]+/g;
  let urlMatch;
  while ((urlMatch = urlPattern.exec(html)) !== null) push(urlMatch[0]);
  return {
    page_url: location.href,
    title: meta('og:title') || document.title || '',
    description: meta('og:description') || meta('description') || '',
    body_text: document.body ? document.body.innerText : '',
    video_urls: urls,
    cover_urls: covers,
    decode_keys: decodeKeys,
  };
})()
"""


def payload_from_page_state(
    state: object,
    info: ChannelsUrlInfo,
    network_video_urls: tuple[str, ...] = (),
) -> ChannelsVideoPayload | None:
    data = state if isinstance(state, dict) else {}
    page_url = str(data.get("page_url") or info.url)

    candidates: list[str] = []
    merged = list(data.get("video_urls") or []) + list(network_video_urls or [])
    for value in merged:
        cleaned = _clean_url(value, base_url=page_url)
        if not cleaned or "media-audio" in cleaned.lower():
            continue
        if cleaned not in candidates:
            candidates.append(cleaned)
    candidates.sort(key=_video_url_rank)
    if not candidates:
        return None

    url = candidates[0]
    title = (
        _clean_text(data.get("title"))
        or _clean_text(data.get("description"))
        or "视频号视频"
    )
    external_id = info.object_id or short_hash(page_url, 16)
    account_name = "视频号用户"
    author_id = f"author:{short_hash(page_url, 8)}"
    covers = _clean_urls(data.get("cover_urls"), base_url=page_url)
    decode_keys = [
        str(key).strip()
        for key in (data.get("decode_keys") or [])
        if str(key).strip()
    ]
    decode_key = decode_keys[0] if decode_keys else ""

    warnings = ["未从页面接口读取到完整视频信息，已使用页面播放地址"]
    if not decode_key:
        warnings.append("未解析到 decodeKey，视频可能未加密或无法解密")

    video = VideoRef(
        external_id=external_id,
        title=title,
        url=page_url,
        canonical_url=page_url,
        author=account_name,
        author_id=author_id,
        cover_url=covers[0] if covers else "",
        description=_clean_text(data.get("description")),
    )
    account = AccountRef(
        platform="wechat_channels",
        name=account_name,
        external_id=author_id,
        source_url=page_url,
    )
    media = ChannelsMedia(
        url=url,
        decode_key=decode_key,
        cover_url=covers[0] if covers else "",
    )
    return ChannelsVideoPayload(
        account=account, video=video, media=media, warnings=warnings
    )


class WechatChannelsAdapter:
    """Resolve a single WeChat Channels video through CDP."""

    def __init__(
        self,
        page: CDPConnection,
        *,
        load_timeout: float = 20.0,
        network_idle_seconds: float = 1.0,
    ) -> None:
        self.page = page
        self.load_timeout = load_timeout
        self.network_idle_seconds = max(0.05, network_idle_seconds)

    def _evaluate_state(self) -> dict[str, Any]:
        try:
            raw = self.page.evaluate(_PAGE_STATE_JS)
        except (CDPError, AttributeError, TypeError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _read_response_body(self, request_id: str) -> str:
        call = getattr(self.page, "call", None)
        if not callable(call):
            return ""
        try:
            body = call(
                "Network.getResponseBody", {"requestId": request_id}, timeout=3
            )
        except (CDPError, AttributeError, TypeError):
            return ""
        if not isinstance(body, dict):
            return ""
        content = body.get("body", "")
        if body.get("base64Encoded"):
            try:
                content = base64.b64decode(content or "")
            except (ValueError, binascii.Error):
                return ""
            try:
                content = content.decode("utf-8")
            except UnicodeDecodeError:
                return ""
        return content if isinstance(content, str) else ""

    def _collect_network(self, timeout: float) -> tuple[list[Any], list[str]]:
        payloads: list[Any] = []
        video_urls: list[str] = []
        wait_for_event = getattr(self.page, "wait_for_event", None)
        if not callable(wait_for_event):
            return payloads, video_urls

        deadline = time.monotonic() + timeout
        last_event = time.monotonic()
        last_json = last_event
        while True:
            now = time.monotonic()
            if now >= deadline:
                break
            if now - last_event >= self.network_idle_seconds:
                break
            if payloads and now - last_json >= self.network_idle_seconds:
                break
            try:
                params = wait_for_event("Network.responseReceived", timeout=0.05)
            except (CDPError, AttributeError, TypeError):
                time.sleep(0.05)
                continue
            if not isinstance(params, dict):
                continue
            response = params.get("response")
            if not isinstance(response, dict):
                continue
            url = str(response.get("url") or "")
            mime = str(response.get("mimeType") or "").lower()
            request_id = str(params.get("requestId") or "")

            is_video = (
                url.startswith("http") and bool(_VIDEO_CDN_RE.search(url))
            ) or mime.startswith("video/")
            is_json = "json" in mime or any(
                marker in url
                for marker in (
                    "mmfinderassistant-bin",
                    "finder-preview/api",
                    "get_feed_info",
                    "cgi-bin",
                )
            )

            if not is_video:
                last_event = time.monotonic()
            if is_json:
                last_json = time.monotonic()
                last_event = last_json

            if is_video and url not in video_urls:
                video_urls.append(url)

            if is_json and request_id:
                content = self._read_response_body(request_id)
                if content:
                    try:
                        parsed = json.loads(content)
                    except (json.JSONDecodeError, ValueError):
                        parsed = None
                    if isinstance(parsed, (dict, list)):
                        payloads.append(parsed)
        return payloads, video_urls

    def _choose_payload(
        self, payloads: list[ChannelsVideoPayload], info: ChannelsUrlInfo
    ) -> ChannelsVideoPayload:
        if info.object_id:
            for candidate in payloads:
                if candidate.video.external_id == info.object_id:
                    return candidate
        for candidate in payloads:
            if candidate.video.canonical_url == info.url:
                return candidate
        return payloads[0]

    def fetch_video(self, url: str) -> ChannelsVideoPayload:
        info = parse_channels_url(url)
        self.page.navigate(info.url)
        try:
            self.page.wait_document_ready(timeout=self.load_timeout)
        except (CDPError, AttributeError, TypeError):
            pass

        state = self._evaluate_state()
        current_url = str(state.get("page_url") or "")
        if not current_url:
            current_url_fn = getattr(self.page, "current_url", None)
            if callable(current_url_fn):
                try:
                    current_url = str(current_url_fn() or "")
                except (CDPError, AttributeError, TypeError):
                    current_url = ""
        if not current_url:
            current_url = info.url

        if current_url != info.url:
            try:
                info = parse_channels_url(current_url)
            except InputError:
                pass

        network_payloads, network_video_urls = self._collect_network(self.load_timeout)

        payloads: list[ChannelsVideoPayload] = []
        for network_payload in network_payloads:
            payloads.extend(
                extract_payloads_from_json(network_payload, page_url=current_url)
            )
        if payloads:
            return self._choose_payload(payloads, info)

        latest_state = self._evaluate_state()
        if latest_state:
            state = latest_state

        fallback = payload_from_page_state(state, info, tuple(network_video_urls))
        if fallback is not None:
            return fallback

        body_text = str(state.get("body_text") or "")
        lowered = body_text.lower()
        if any(pattern.lower() in lowered for pattern in _CHALLENGE_PATTERNS):
            raise AuthRequiredError("视频号页面要求登录或人工验证")
        raise ArticleParseError(
            "未能从视频号页面解析视频地址，可能需要登录、内容不可访问或页面结构已变化"
        )
