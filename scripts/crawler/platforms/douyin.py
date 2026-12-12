"""Douyin single-video adapter built on Chrome page evaluation."""

from __future__ import annotations

import html
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

from ..browser.cdp import CDPConnection
from ..errors import ArticleParseError, AuthRequiredError, CDPError, InputError
from ..models import AccountRef, NoteRef, VideoRef
from ..utils import parse_published_at

DOUYIN_HOSTS = {"douyin.com", "iesdouyin.com"}
DOUYIN_HOST_SUFFIXES = (".douyin.com", ".iesdouyin.com")
DOUYIN_VIDEO_URL = "https://www.douyin.com/video/{aweme_id}"
DOUYIN_NOTE_URL = "https://www.douyin.com/note/{aweme_id}"
DOUYIN_PROFILE_URL = "https://www.douyin.com/user/{sec_uid}"

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_VIDEO_PATH_RE = re.compile(r"/(?:share/)?video/([0-9]+)")
_NOTE_PATH_RE = re.compile(r"/(?:share/)?note/([0-9]+)")
_CONTENT_PATH_RE = re.compile(r"/(?:share/)?(?:video|note)/([0-9]+)")
_PROFILE_PATH_RE = re.compile(r"^/user/([A-Za-z0-9_-]+)/?$")
_PROFILE_VIDEO_ID_RE = re.compile(r"(?:/video/|/note/)([0-9]{15,20})")
_TRAILING_SHARE_PUNCTUATION = ".,;:!?)]}，。；：！？）】》」』、"
_CHALLENGE_PATTERNS = (
    "安全验证",
    "完成验证",
    "访问频繁",
    "操作频繁",
    "验证码",
    "captcha",
    "verify",
    "访问过于频繁",
    "请求过于频繁",
)


@dataclass(frozen=True)
class DouyinUrlInfo:
    kind: str
    url: str
    aweme_id: str = ""


@dataclass(frozen=True)
class DouyinPlayTrack:
    urls: tuple[str, ...] = ()
    play_api: str = ""
    video_format: str = ""
    width: int = 0
    height: int = 0
    bitrate: int = 0
    data_size: int = 0
    is_h265: bool = False
    gear_name: str = ""

    @property
    def candidates(self) -> tuple[str, ...]:
        if self.play_api:
            return (*self.urls, self.play_api)
        return self.urls


@dataclass(frozen=True)
class DouyinVideoPlayAuth:
    aweme_id: str
    tracks: tuple[DouyinPlayTrack, ...]
    source: str = "window.player.videoList"


@dataclass(frozen=True)
class DouyinProfileUrlInfo:
    sec_uid: str
    url: str


@dataclass(frozen=True)
class DouyinProfileItem:
    aweme_id: str
    url: str
    title: str = ""


@dataclass(frozen=True)
class DouyinProfileListing:
    sec_uid: str
    name: str
    url: str
    items: tuple[DouyinProfileItem, ...]


@dataclass(frozen=True)
class DouyinVideoPayload:
    account: AccountRef
    video: VideoRef
    video_urls: tuple[str, ...]
    play_auth: DouyinVideoPlayAuth
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DouyinNoteImage:
    urls: tuple[str, ...]
    width: int = 0
    height: int = 0
    uri: str = ""


@dataclass(frozen=True)
class DouyinNotePayload:
    account: AccountRef
    note: NoteRef
    images: tuple[DouyinNoteImage, ...]
    warnings: list[str] = field(default_factory=list)


def _is_douyin_host(host: str) -> bool:
    lowered = (host or "").lower()
    return lowered in DOUYIN_HOSTS or lowered.endswith(DOUYIN_HOST_SUFFIXES)


def extract_douyin_url(value: str) -> str:
    """Extract the first HTTP(S) URL from a full Douyin share message."""

    match = _URL_RE.search(value or "")
    if match is None:
        raise InputError(f"未找到抖音链接: {value}")
    return match.group(0).rstrip(_TRAILING_SHARE_PUNCTUATION)


def parse_douyin_url(value: str) -> DouyinUrlInfo:
    url = extract_douyin_url(value)
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() not in {"http", "https"} or not _is_douyin_host(host):
        raise InputError(f"不是抖音链接: {url}")

    video_path_match = _VIDEO_PATH_RE.search(parts.path)
    note_path_match = _NOTE_PATH_RE.search(parts.path)
    query = parse_qs(parts.query, keep_blank_values=True)
    modal_ids = query.get("modal_id") or query.get("aweme_id") or []
    aweme_id = (
        video_path_match.group(1)
        if video_path_match
        else note_path_match.group(1)
        if note_path_match
        else str(modal_ids[0])
        if modal_ids
        else ""
    )
    if aweme_id and not aweme_id.isdigit():
        raise InputError(f"抖音作品 ID 无效: {aweme_id}")

    normalized = urlunsplit(("https", parts.netloc, parts.path or "/", parts.query, ""))
    if aweme_id:
        kind = "note" if note_path_match and not video_path_match else "video"
        return DouyinUrlInfo(kind=kind, url=normalized, aweme_id=aweme_id)
    if host == "v.douyin.com" and re.fullmatch(r"/[A-Za-z0-9_-]+/?", parts.path or ""):
        return DouyinUrlInfo(kind="short", url=normalized)
    raise InputError(f"无法识别抖音作品链接: {url}")


def parse_douyin_profile_url(value: str) -> DouyinProfileUrlInfo:
    url = extract_douyin_url(value)
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() not in {"http", "https"} or not _is_douyin_host(host):
        raise InputError(f"不是抖音链接: {url}")
    match = _PROFILE_PATH_RE.fullmatch(parts.path or "")
    if not match:
        raise InputError(f"不是抖音用户主页链接: {url}")
    sec_uid = match.group(1)
    return DouyinProfileUrlInfo(
        sec_uid=sec_uid,
        url=DOUYIN_PROFILE_URL.format(sec_uid=sec_uid),
    )


def canonical_douyin_video_url(aweme_id: str) -> str:
    return DOUYIN_VIDEO_URL.format(aweme_id=aweme_id)


def canonical_douyin_note_url(aweme_id: str) -> str:
    return DOUYIN_NOTE_URL.format(aweme_id=aweme_id)


_DOUYIN_EXTRACT_JS = r"""
(() => {
  const meta = (name) => {
    const node = document.querySelector(
      'meta[property="' + name + '"], meta[name="' + name + '"]'
    );
    return node ? String(node.content || '').trim() : '';
  };
  const textOf = (...selectors) => {
    for (const selector of selectors) {
      const node = document.querySelector(selector);
      const value = node ? String(node.innerText || node.textContent || '').trim() : '';
      if (value) return value;
    }
    return '';
  };
  const roots = [];
  const seen = new Set();
  const addRoot = (value) => {
    if (value && typeof value === 'object') roots.push(value);
  };
  for (const name of [
    '_ROUTER_DATA',
    '_SSR_HYDRATED_DATA',
    '__INITIAL_STATE__',
    '__NEXT_DATA__',
    'RENDER_DATA',
    '__DEFAULT_SCOPE__'
  ]) {
    try { addRoot(window[name]); } catch (error) {}
  }

  const parseCandidate = (raw) => {
    if (!raw) return;
    const candidates = [raw];
    try { candidates.push(decodeURIComponent(raw)); } catch (error) {}
    for (const candidate of candidates) {
      try { addRoot(JSON.parse(candidate)); } catch (error) {}
    }
  };

  const parsePacePayload = (raw) => {
    if (!raw.startsWith('self.__pace_f.push(')) return;
    const start = raw.indexOf('(');
    const end = raw.lastIndexOf(')');
    if (start < 0 || end <= start) return;
    try {
      const outer = JSON.parse(raw.slice(start + 1, end));
      const payload = Array.isArray(outer) && typeof outer[1] === 'string'
        ? outer[1]
        : '';
      if (!payload) return;
      const colon = payload.indexOf(':');
      const body = colon > 0 && colon < 24 ? payload.slice(colon + 1) : payload;
      parseCandidate(body);
    } catch (error) {}
  };

  for (const script of Array.from(document.scripts || [])) {
    const raw = String(script.textContent || '').trim();
    if (!raw) continue;
    if (script.id === 'RENDER_DATA' || script.type === 'application/json') {
      parseCandidate(raw);
    }
    const jsonParse = raw.match(/JSON\.parse\(\s*(['"])(.*?)\1\s*\)/s);
    if (jsonParse) {
      try { parseCandidate(JSON.parse('"' + jsonParse[2].replace(/\\/g, '\\\\') + '"')); }
      catch (error) {}
    }
    parsePacePayload(raw);
    if (raw.includes('_ROUTER_DATA') || raw.includes('_SSR_HYDRATED_DATA')) {
      const equals = raw.indexOf('=');
      if (equals >= 0) {
        parseCandidate(raw.slice(equals + 1).trim().replace(/;\s*$/, ''));
      }
    }
  }

  const pathIdMatch = location.pathname.match(/\/(?:share\/)?(?:video|note)\/([0-9]+)/);
  const expectedId = pathIdMatch ? pathIdMatch[1] : '';
  let best = null;
  let bestScore = -1;
  const queue = roots.slice();
  let inspected = 0;
  while (queue.length && inspected < 200000) {
    const value = queue.shift();
    inspected += 1;
    if (!value || typeof value !== 'object' || seen.has(value)) continue;
    seen.add(value);
    try {
      if (value === window || value.window === value) continue;
      if (typeof Node !== 'undefined' && value instanceof Node) continue;
    } catch (error) {
      continue;
    }
    try {
      const id = String(value.aweme_id || value.awemeId || value.video_id || '');
      if (id && (
        value.video || value.videoInfo || value.aweme_detail ||
        (Array.isArray(value.images) && value.images.length)
      )) {
        let score = 0;
        if (expectedId && id === expectedId) score += 1000;
        if (value.video || value.videoInfo) score += 50;
        if (Array.isArray(value.images) && value.images.length) score += 80;
        if (Number(value.awemeType || 0) === 68) score += 20;
        if (value.desc) score += 20;
        if (value.author) score += 10;
        if (value.statistics) score += 5;
        if (score > bestScore) {
          best = value;
          bestScore = score;
        }
      }
    } catch (error) {}
    if (Array.isArray(value)) {
      for (const child of value) queue.push(child);
    } else {
      for (const key of Object.keys(value)) {
        try {
          const child = value[key];
          if (child && typeof child === 'object') queue.push(child);
        } catch (error) {}
      }
    }
  }

  const item = best || {};
  const video = item.video || item.videoInfo || {};
  const author = item.author || item.authorInfo || {};
  const urls = [];
  const covers = [];
  const images = [];
  const addUrls = (target, value) => {
    if (!value) return;
    if (typeof value === 'string') {
      target.push(value);
      return;
    }
    if (Array.isArray(value)) {
      for (const child of value) addUrls(target, child);
      return;
    }
    if (typeof value === 'object') {
      for (const key of ['url_list', 'urlList', 'urls']) {
        if (value[key]) {
          addUrls(target, value[key]);
          return;
        }
      }
      for (const key of ['src', 'main_url', 'backup_url_1', 'fallback_url']) {
        if (value[key]) {
          addUrls(target, value[key]);
        }
      }
    }
  };

  const bitRates = Array.isArray(video.bit_rate)
    ? video.bit_rate.slice().sort(
        (left, right) => Number(right.bit_rate || 0) - Number(left.bit_rate || 0)
      )
    : [];
  for (const rate of bitRates) addUrls(urls, rate.play_addr || rate.playAddr);
  addUrls(urls, video.play_addr);
  addUrls(urls, video.play_addr_h264);
  addUrls(urls, video.play_addr_265);
  addUrls(urls, video.download_addr);
  addUrls(urls, video.download_addr_h264);
  addUrls(covers, video.cover);
  addUrls(covers, video.origin_cover);
  addUrls(covers, video.dynamic_cover);
  addUrls(covers, video.cover_original_scale);

  const videoNode = document.querySelector('video');
  if (videoNode) {
    addUrls(urls, videoNode.currentSrc || videoNode.src || '');
    if (videoNode.poster) covers.push(videoNode.poster);
    for (const source of Array.from(videoNode.querySelectorAll('source'))) {
      addUrls(urls, source.currentSrc || source.src || '');
    }
  }
  try {
    const poster = window.player && window.player.config && window.player.config.poster;
    if (poster) covers.push(poster);
  } catch (error) {}
  try {
    for (const entry of performance.getEntriesByType('resource')) {
      const resourceUrl = String(entry.name || '');
      if (/media-audio/i.test(resourceUrl)) continue;
      if (/\.mp4(?:\?|$)|douyinvod|aweme\/v1\/play|video\/tos/i.test(resourceUrl)) {
        urls.push(resourceUrl);
      }
    }
  } catch (error) {}

  const ogImage = meta('og:image') || meta('twitter:image');
  if (ogImage) covers.push(ogImage);

  const playTracks = [];
  const addTrack = (track) => {
    if (!track || typeof track !== 'object') return;
    const trackUrls = [];
    addUrls(trackUrls, track.playAddr || track.play_addr || track.url);
    addUrls(trackUrls, track.main_url);
    addUrls(trackUrls, track.backup_url_1);
    addUrls(trackUrls, track.fallback_url);
    const playApi = String(track.playApi || track.play_api || '').trim();
    if (!trackUrls.length && !playApi) return;
    playTracks.push({
      urls: [...new Set(trackUrls.filter(Boolean))],
      play_api: playApi,
      format: String(track.videoFormat || track.format || '').toLowerCase(),
      width: Number(track.width || 0) || 0,
      height: Number(track.height || 0) || 0,
      bitrate: Number(track.bitRate || track.bitrate || 0) || 0,
      data_size: Number(track.dataSize || track.size || 0) || 0,
      is_h265: Number(track.isH265 || 0) === 1 || String(track.codecType || '').includes('h265'),
      gear_name: String(track.gearName || '')
    });
  };
  try {
    if (window.player && Array.isArray(window.player.videoList)) {
      for (const track of window.player.videoList) addTrack(track);
    }
  } catch (error) {}
  try {
    if (window.player && window.player.curDefinition) {
      addTrack(window.player.curDefinition);
    }
  } catch (error) {}

  if (Array.isArray(item.images)) {
    for (const image of item.images) {
      if (!image || typeof image !== 'object') continue;
      const source = [];
      addUrls(source, image.urlList || image.url_list || image.displayImage || image);
      const unique = [...new Set(source.filter(Boolean))];
      if (!unique.length) continue;
      images.push({
        urls: unique,
        width: Number(image.width || 0) || 0,
        height: Number(image.height || 0) || 0,
        uri: String(image.uri || '')
      });
    }
  }

  let title = String(
    item.desc ||
    item.title ||
    item.aweme_desc ||
    meta('og:title') ||
    meta('twitter:title') ||
    textOf(
      '[data-e2e="video-desc"]',
      '[data-e2e="video-title"]',
      '[data-e2e="detail-video-info"] [data-e2e="video-desc"]',
      'h1'
    ) ||
    document.title ||
    ''
  ).trim();
  title = title.replace(/\s*[-|_]\s*抖音\s*$/i, '').trim();
  const description = String(
    item.desc ||
    item.aweme_desc ||
    textOf('[data-e2e="video-desc"]') ||
    ''
  ).trim();
  const userInfoText = textOf('[data-e2e="user-info"]');
  const userInfoName = userInfoText
    .replace(/\s*(认证徽章|店铺账号|粉丝|获赞|关注).*$/s, '')
    .trim();
  let authorName = String(
    author.nickname ||
    author.nickName ||
    author.name ||
    userInfoName ||
    textOf(
      '[data-e2e="video-author"] [data-e2e="user-name"]',
      '[data-e2e="video-author"]',
      '.author-name'
    ) ||
    ''
  ).trim();
  let authorId = String(author.sec_uid || author.secUid || author.uid || author.id || '');
  if (!authorId) {
    const userLink = Array.from(document.querySelectorAll('a[href*="/user/"]')).find((node) => {
      const href = String(node.href || '');
      return !/\/user\/self(?:[/?#]|$)/.test(href);
    });
    const href = userLink ? String(userLink.href || '') : '';
    const userMatch = href.match(/\/user\/([^/?#]+)/);
    authorId = userMatch ? userMatch[1] : '';
  }
  const createTime = Number(item.create_time || item.createTime || 0) || null;
  const duration = Number(video.duration || item.duration || 0) || null;
  const publishedRaw = textOf('[data-e2e="detail-video-publish-time"]')
    .replace(/^发布时间\s*[:：]\s*/, '')
    .trim();
  let playerDuration = 0;
  try {
    playerDuration = Number(window.player && window.player._duration || 0) || 0;
  } catch (error) {}
  const bodyText = String(document.body ? document.body.innerText : '').slice(0, 20000);

  return {
    page_url: location.href,
    expected_id: expectedId,
    aweme_id: String(item.aweme_id || item.awemeId || item.video_id || expectedId || ''),
    title,
    description,
    author_name: authorName,
    author_id: authorId,
    create_time: createTime,
    published_raw: publishedRaw,
    duration_ms: duration,
    duration_seconds: playerDuration || null,
    cover_urls: [...new Set(covers.filter(Boolean))].slice(0, 10),
    images: images.slice(0, 100),
    content_kind: images.length ? 'note' : 'video',
    video_urls: [...new Set(urls.filter(Boolean))].slice(0, 30),
    play_tracks: playTracks.slice(0, 80),
    play_auth_source: 'window.player.videoList',
    body_text: bodyText
  };
})()
"""


class DouyinAdapter:
    def __init__(
        self,
        page: CDPConnection,
        *,
        load_timeout: float = 20.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.page = page
        self.load_timeout = load_timeout
        self._sleep = sleep

    def _clean_candidate_urls(self, values: object, *, base_url: str) -> list[str]:
        if not isinstance(values, list):
            return []
        candidates: list[str] = []
        for raw in values:
            value = html.unescape(str(raw or "")).strip()
            if not value or value.startswith(("data:", "blob:")):
                continue
            if value.startswith("//"):
                value = f"https:{value}"
            absolute = urljoin(base_url, value)
            parts = urlsplit(absolute)
            if parts.scheme not in {"http", "https"} or not parts.netloc:
                continue
            if absolute not in candidates:
                candidates.append(absolute)
        return candidates

    def _clean_single_url(self, value: object, *, base_url: str) -> str:
        cleaned = self._clean_candidate_urls([value], base_url=base_url)
        return cleaned[0] if cleaned else ""

    def _build_play_tracks(
        self, values: object, *, base_url: str
    ) -> list[DouyinPlayTrack]:
        if not isinstance(values, list):
            return []
        tracks: list[DouyinPlayTrack] = []
        seen: set[tuple[str, ...]] = set()
        for item in values:
            if not isinstance(item, dict):
                continue
            urls = tuple(self._clean_candidate_urls(item.get("urls"), base_url=base_url))
            play_api = self._clean_single_url(item.get("play_api"), base_url=base_url)
            signature = (*urls, play_api)
            if not any(signature) or signature in seen:
                continue
            seen.add(signature)
            try:
                width = int(float(item.get("width") or 0))
                height = int(float(item.get("height") or 0))
                bitrate = int(float(item.get("bitrate") or 0))
                data_size = int(float(item.get("data_size") or 0))
            except (TypeError, ValueError):
                width = height = bitrate = data_size = 0
            tracks.append(
                DouyinPlayTrack(
                    urls=urls,
                    play_api=play_api,
                    video_format=str(item.get("format") or "").lower(),
                    width=max(0, width),
                    height=max(0, height),
                    bitrate=max(0, bitrate),
                    data_size=max(0, data_size),
                    is_h265=bool(item.get("is_h265")),
                    gear_name=self._clean_text(item.get("gear_name")),
                )
            )
        return tracks

    def _network_video_urls(self) -> list[str]:
        wait_for_event = getattr(self.page, "wait_for_event", None)
        if not callable(wait_for_event):
            return []
        candidates: list[str] = []

        def is_video_response(params: dict[str, Any]) -> bool:
            response = params.get("response", {})
            if not isinstance(response, dict):
                return False
            mime_type = str(response.get("mimeType", "") or "").lower()
            url = str(response.get("url", "") or "")
            if "media-audio" in url.lower():
                return False
            return mime_type.startswith("video/") or bool(
                re.search(r"douyinvod|aweme/v1/play|\.mp4(?:\?|$)", url, re.IGNORECASE)
            )

        for _ in range(20):
            try:
                params = wait_for_event(
                    "Network.responseReceived", timeout=0.05, predicate=is_video_response
                )
            except (CDPError, AttributeError, TypeError):
                break
            response = params.get("response", {})
            url = str(response.get("url", "") or "") if isinstance(response, dict) else ""
            if url and url not in candidates:
                candidates.append(url)
        return candidates

    @staticmethod
    def _clean_text(value: object) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    @staticmethod
    def _duration_seconds(value: object) -> int | None:
        try:
            milliseconds = int(float(value))
        except (TypeError, ValueError):
            return None
        if milliseconds <= 0:
            return None
        return max(1, round(milliseconds / 1000))

    @staticmethod
    def _whole_seconds(value: object) -> int | None:
        try:
            seconds = int(round(float(value)))
        except (TypeError, ValueError):
            return None
        return seconds if seconds > 0 else None

    @staticmethod
    def _image_url_rank(url: str) -> int:
        path = urlsplit(url).path.lower()
        if path.endswith((".jpg", ".jpeg")):
            return 3
        if path.endswith(".png"):
            return 2
        if path.endswith(".webp"):
            return 1
        return 0

    def _build_note_images(
        self, values: object, *, base_url: str
    ) -> list[DouyinNoteImage]:
        if not isinstance(values, list):
            return []
        images: list[DouyinNoteImage] = []
        for item in values:
            if not isinstance(item, dict):
                continue
            urls = self._clean_candidate_urls(item.get("urls"), base_url=base_url)
            if not urls:
                continue
            urls = sorted(dict.fromkeys(urls), key=self._image_url_rank, reverse=True)
            try:
                width = int(float(item.get("width") or 0))
                height = int(float(item.get("height") or 0))
            except (TypeError, ValueError):
                width = height = 0
            images.append(
                DouyinNoteImage(
                    urls=tuple(urls),
                    width=max(0, width),
                    height=max(0, height),
                    uri=self._clean_text(item.get("uri")),
                )
            )
        return images

    def _load_page_data(self, info: DouyinUrlInfo) -> dict[str, Any]:
        self.page.navigate(info.url)
        try:
            self.page.wait_document_ready(timeout=self.load_timeout)
        except CDPError:
            pass

        deadline = time.monotonic() + self.load_timeout
        data: dict[str, Any] = {}
        kicked_playback = False
        while True:
            try:
                raw = self.page.evaluate(_DOUYIN_EXTRACT_JS)
                data = raw if isinstance(raw, dict) else {}
            except CDPError:
                data = {}

            page_url = str(data.get("page_url") or info.url)
            note_ready = bool(
                self._build_note_images(data.get("images"), base_url=page_url)
            )
            tracks_ready = bool(self._build_play_tracks(
                data.get("play_tracks"), base_url=page_url
            ))
            urls_ready = bool(
                self._clean_candidate_urls(data.get("video_urls"), base_url=page_url)
            )
            if data.get("aweme_id") and (note_ready or tracks_ready or urls_ready):
                break

            if not kicked_playback and time.monotonic() > deadline - self.load_timeout + 1:
                kicked_playback = True
                try:
                    self.page.evaluate(
                        "(() => { const v = document.querySelector('video');"
                        "if (v) v.play().catch(() => {}); return !!v; })()"
                    )
                except CDPError:
                    pass
            if time.monotonic() >= deadline:
                break
            self._sleep(0.25)
        return data

    def _video_payload_from_data(
        self, info: DouyinUrlInfo, data: dict[str, Any]
    ) -> DouyinVideoPayload:
        page_url = str(data.get("page_url") or info.url)
        network_urls = self._network_video_urls()
        tracks = self._build_play_tracks(data.get("play_tracks"), base_url=page_url)
        if not tracks and network_urls:
            tracks = [
                DouyinPlayTrack(
                    urls=tuple(self._clean_candidate_urls(network_urls, base_url=page_url))
                )
            ]
        video_urls: list[str] = []
        for track in tracks:
            for candidate in track.candidates:
                if candidate and candidate not in video_urls:
                    video_urls.append(candidate)
        for candidate in self._clean_candidate_urls(
            list(data.get("video_urls") or []) + network_urls,
            base_url=page_url,
        ):
            if candidate not in video_urls:
                video_urls.append(candidate)
        aweme_id = str(data.get("expected_id") or data.get("aweme_id") or info.aweme_id or "")
        if not aweme_id:
            path_match = _CONTENT_PATH_RE.search(urlsplit(page_url).path)
            aweme_id = path_match.group(1) if path_match else ""

        if not aweme_id or not video_urls:
            body_text = str(data.get("body_text") or "")
            if any(pattern.lower() in body_text.lower() for pattern in _CHALLENGE_PATTERNS):
                raise AuthRequiredError("抖音页面要求登录或人工验证")
            raise ArticleParseError(
                "未能从抖音页面解析视频地址，可能视频不可访问、需要登录或页面结构已变化"
            )

        title = self._clean_text(data.get("title"))
        description = self._clean_text(data.get("description"))
        if not title:
            title = description or f"抖音视频 {aweme_id}"
        if not description:
            description = title
        author_name = self._clean_text(data.get("author_name")) or "抖音用户"
        author_id = self._clean_text(data.get("author_id")) or f"author:{author_name}"
        cover_urls = self._clean_candidate_urls(
            data.get("cover_urls"), base_url=page_url
        )
        canonical_url = canonical_douyin_video_url(aweme_id)
        video = VideoRef(
            external_id=aweme_id,
            title=title,
            url=page_url,
            canonical_url=canonical_url,
            published_at=parse_published_at(
                data.get("create_time") or data.get("published_raw")
            ),
            author=author_name,
            author_id=author_id,
            cover_url=cover_urls[0] if cover_urls else "",
            description=description,
            duration_seconds=(
                self._duration_seconds(data.get("duration_ms"))
                or self._whole_seconds(data.get("duration_seconds"))
            ),
        )
        account = AccountRef(
            platform="douyin",
            name=author_name,
            external_id=author_id,
            source_url=page_url,
        )
        return DouyinVideoPayload(
            account=account,
            video=video,
            video_urls=tuple(video_urls),
            play_auth=DouyinVideoPlayAuth(
                aweme_id=aweme_id,
                tracks=tuple(tracks),
                source=str(data.get("play_auth_source") or "window.player.videoList"),
            ),
        )

    def _note_payload_from_data(
        self, info: DouyinUrlInfo, data: dict[str, Any]
    ) -> DouyinNotePayload:
        page_url = str(data.get("page_url") or info.url)
        images = self._build_note_images(data.get("images"), base_url=page_url)
        aweme_id = str(data.get("expected_id") or data.get("aweme_id") or info.aweme_id or "")
        if not aweme_id:
            path_match = _NOTE_PATH_RE.search(urlsplit(page_url).path)
            aweme_id = path_match.group(1) if path_match else ""
        if not aweme_id or not images:
            body_text = str(data.get("body_text") or "")
            if any(pattern.lower() in body_text.lower() for pattern in _CHALLENGE_PATTERNS):
                raise AuthRequiredError("抖音页面要求登录或人工验证")
            raise ArticleParseError(
                "未能从抖音页面解析图文图片，可能内容不可访问、需要登录或页面结构已变化"
            )

        title = self._clean_text(data.get("title"))
        description = self._clean_text(data.get("description"))
        if not title:
            title = description or f"抖音图文 {aweme_id}"
        if not description:
            description = title
        author_name = self._clean_text(data.get("author_name")) or "抖音用户"
        author_id = self._clean_text(data.get("author_id")) or f"author:{author_name}"
        cover_urls = self._clean_candidate_urls(
            data.get("cover_urls"), base_url=page_url
        )
        note = NoteRef(
            external_id=aweme_id,
            title=title,
            url=page_url,
            canonical_url=canonical_douyin_note_url(aweme_id),
            published_at=parse_published_at(
                data.get("create_time") or data.get("published_raw")
            ),
            author=author_name,
            author_id=author_id,
            cover_url=(
                cover_urls[0]
                if cover_urls
                else images[0].urls[0]
                if images and images[0].urls
                else ""
            ),
            description=description,
            image_count=len(images),
        )
        account = AccountRef(
            platform="douyin",
            name=author_name,
            external_id=author_id,
            source_url=page_url,
        )
        return DouyinNotePayload(account=account, note=note, images=tuple(images))

    def fetch_content(self, url: str) -> DouyinVideoPayload | DouyinNotePayload:
        """Fetch either a Douyin video or an image-note from one browser visit."""

        info = parse_douyin_url(url)
        data = self._load_page_data(info)
        page_url = str(data.get("page_url") or info.url)
        if self._build_note_images(data.get("images"), base_url=page_url):
            return self._note_payload_from_data(info, data)
        return self._video_payload_from_data(info, data)

    def fetch_video(self, url: str) -> DouyinVideoPayload:
        payload = self.fetch_content(url)
        if isinstance(payload, DouyinNotePayload):
            raise ArticleParseError("该链接是抖音图文作品，不是视频")
        return payload

    def fetch_note(self, url: str) -> DouyinNotePayload:
        payload = self.fetch_content(url)
        if isinstance(payload, DouyinVideoPayload):
            raise ArticleParseError("该链接是抖音视频作品，不是图文")
        return payload


_PROFILE_EXTRACT_JS = r"""
(() => {
  const seen = new Set();
  const items = [];
  const add = (href, title) => {
    const text = String(href || '');
    const match = text.match(/(?:\/video\/|\/note\/)([0-9]{15,20})/);
    if (!match || seen.has(match[1])) return;
    seen.add(match[1]);
    let absolute = text;
    try { absolute = new URL(text, location.href).href; } catch (error) {}
    items.push({
      aweme_id: match[1],
      url: absolute,
      title: String(title || '').trim().slice(0, 500)
    });
  };
  let anchors = Array.from(document.querySelectorAll(
    '[data-e2e="user-post-item"] a[href*="/video/"], ' +
    '[data-e2e="user-post-item"] a[href*="/note/"]'
  ));
  if (!anchors.length) {
    anchors = Array.from(document.querySelectorAll(
      'a[href*="/video/"], a[href*="/note/"]'
    ));
  }
  for (const anchor of anchors) {
    const card = anchor.closest(
      '[data-e2e="user-post-item"], li, article, [class*="item"]'
    );
    const image = anchor.querySelector('img');
    const title =
      anchor.getAttribute('aria-label') ||
      anchor.getAttribute('title') ||
      (image && image.getAttribute('alt')) ||
      (card ? String(card.innerText || card.textContent || '').trim() : '');
    add(anchor.href || anchor.getAttribute('href'), title);
  }
  const profileName =
    (document.querySelector('[data-e2e="user-title"]') || {}).innerText ||
    (document.querySelector('[data-e2e="user-info"]') || {}).innerText ||
    '';
  return {
    page_url: location.href,
    page_title: document.title || '',
    profile_name: String(profileName).trim().split('\n')[0],
    items,
    body_text: String(document.body ? document.body.innerText : '').slice(0, 20000)
  };
})()
"""


class DouyinProfileAdapter:
    """Discover the newest videos on a Douyin user homepage."""

    def __init__(
        self,
        page: CDPConnection,
        *,
        load_timeout: float = 20.0,
        max_scrolls: int = 12,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.page = page
        self.load_timeout = load_timeout
        self.max_scrolls = max_scrolls
        self._sleep = sleep

    @staticmethod
    def _merge_items(
        target: list[DouyinProfileItem], candidates: list[DouyinProfileItem]
    ) -> None:
        seen = {item.aweme_id for item in target}
        for item in candidates:
            if item.aweme_id and item.aweme_id not in seen:
                seen.add(item.aweme_id)
                target.append(item)

    def _collect_dom_items(self) -> dict[str, Any]:
        raw = self.page.evaluate(_PROFILE_EXTRACT_JS)
        return raw if isinstance(raw, dict) else {}

    def _collect_api_items(self) -> list[DouyinProfileItem]:
        wait_for_event = getattr(self.page, "wait_for_event", None)
        call = getattr(self.page, "call", None)
        if not callable(wait_for_event) or not callable(call):
            return []

        def is_post_response(params: dict[str, Any]) -> bool:
            response = params.get("response", {})
            url = str(response.get("url", "") or "") if isinstance(response, dict) else ""
            return "/aweme/v1/web/aweme/post/" in url

        items: list[DouyinProfileItem] = []
        while True:
            try:
                params = wait_for_event(
                    "Network.responseReceived", timeout=0.05, predicate=is_post_response
                )
            except (CDPError, AttributeError, TypeError):
                break
            request_id = str(params.get("requestId", "") or "")
            if not request_id:
                continue
            try:
                body_result = call("Network.getResponseBody", {"requestId": request_id})
                body = str(body_result.get("body", "") or "")
                if body_result.get("base64Encoded"):
                    import base64

                    body = base64.b64decode(body).decode("utf-8", errors="replace")
                payload = json.loads(body)
            except (CDPError, ValueError, UnicodeDecodeError):
                continue
            aweme_list = payload.get("aweme_list") if isinstance(payload, dict) else None
            if not isinstance(aweme_list, list):
                continue
            for aweme in aweme_list:
                if not isinstance(aweme, dict):
                    continue
                aweme_id = str(aweme.get("aweme_id") or "")
                if not aweme_id.isdigit():
                    continue
                items.append(
                    DouyinProfileItem(
                        aweme_id=aweme_id,
                        url=canonical_douyin_video_url(aweme_id),
                        title=re.sub(
                            r"\s+", " ", str(aweme.get("desc") or "")
                        ).strip(),
                    )
                )
        return items

    @staticmethod
    def _profile_name(value: object) -> str:
        name = re.sub(r"\s+", " ", str(value or "")).strip()
        return re.sub(r"的抖音主页$", "", name).strip()

    def list_recent_items(
        self,
        profile_url: str,
        *,
        limit: int = 10,
        name_hint: str = "",
    ) -> DouyinProfileListing:
        info = parse_douyin_profile_url(profile_url)
        self.page.navigate(info.url)
        try:
            self.page.wait_document_ready(timeout=self.load_timeout)
        except CDPError:
            pass

        deadline = time.monotonic() + self.load_timeout
        items: list[DouyinProfileItem] = []
        page_data: dict[str, Any] = {}
        scrolls = 0
        while True:
            api_items = self._collect_api_items()
            if api_items:
                self._merge_items(items, api_items)
            page_data = self._collect_dom_items()
            dom_items: list[DouyinProfileItem] = []
            for raw_item in page_data.get("items", []):
                if not isinstance(raw_item, dict):
                    continue
                aweme_id = str(raw_item.get("aweme_id") or "")
                if not aweme_id.isdigit():
                    continue
                dom_items.append(
                    DouyinProfileItem(
                        aweme_id=aweme_id,
                        url=str(raw_item.get("url") or canonical_douyin_video_url(aweme_id)),
                        title=str(raw_item.get("title") or ""),
                    )
                )
            self._merge_items(items, dom_items)

            if len(items) >= limit or time.monotonic() >= deadline:
                break
            if scrolls >= self.max_scrolls:
                break
            scrolls += 1
            try:
                self.page.evaluate(
                    "window.scrollBy(0, Math.max(window.innerHeight || 800, 800) * 2)"
                )
            except CDPError:
                pass
            self._sleep(0.6)

        body_text = str(page_data.get("body_text") or "")
        if not items:
            if any(pattern.lower() in body_text.lower() for pattern in _CHALLENGE_PATTERNS):
                raise AuthRequiredError("抖音主页要求登录或人工验证")
            raise ArticleParseError("未能从抖音主页发现作品，可能页面结构已变化或主页不可访问")

        page_name = self._profile_name(page_data.get("profile_name"))
        author_name = name_hint.strip() or page_name or f"抖音用户 {info.sec_uid[:8]}"
        return DouyinProfileListing(
            sec_uid=info.sec_uid,
            name=author_name,
            url=str(page_data.get("page_url") or info.url),
            items=tuple(items[:limit]),
        )
