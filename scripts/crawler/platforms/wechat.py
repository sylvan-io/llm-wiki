"""WeChat Official Account adapter built on CDP page evaluation."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlsplit

from ..browser.cdp import CDPConnection
from ..errors import ArticleParseError, AuthRequiredError, InputError
from ..models import AccountRef, ArticleRef
from ..utils import article_external_id, canonicalize_url, parse_published_at
from .base import ArticlePayload

WECHAT_HOST = "mp.weixin.qq.com"
WECHAT_PROFILE_URL = "https://mp.weixin.qq.com/mp/profile_ext"

_CHALLENGE_PATTERNS = (
    "环境异常",
    "访问过于频繁",
    "请完成验证",
    "安全验证",
    "操作频繁",
    "operation is too frequent",
    "wappoc_appmsgcaptcha",
    "请在微信客户端打开链接",
)


@dataclass(frozen=True)
class WechatUrlInfo:
    kind: str
    url: str
    biz: str = ""
    mid: str = ""
    idx: str = ""
    sn: str = ""


def _query_value(query: dict[str, list[str]], *names: str) -> str:
    for name in names:
        values = query.get(name)
        if values and values[0]:
            return values[0]
    return ""


def parse_wechat_url(url: str) -> WechatUrlInfo:
    """Classify and validate a WeChat article or profile URL."""

    parts = urlsplit((url or "").strip())
    if parts.scheme not in {"http", "https"}:
        raise InputError(f"仅支持 http/https 微信链接: {url}")
    if (parts.hostname or "").lower() != WECHAT_HOST:
        raise InputError(f"不是微信公众号链接: {url}")
    query = parse_qs(parts.query, keep_blank_values=True)
    biz = _query_value(query, "__biz", "biz")
    mid = _query_value(query, "mid", "appmsgid")
    idx = _query_value(query, "idx", "itemidx")
    sn = _query_value(query, "sn")
    normalized = parts._replace(scheme="https", fragment="").geturl()

    if parts.path.rstrip("/") == "/mp/profile_ext" or _query_value(query, "action") == "home":
        return WechatUrlInfo(kind="profile", url=normalized, biz=biz)
    if parts.path in {"/s", "/s/"} or parts.path.startswith("/s/") or (mid and idx):
        return WechatUrlInfo(
            kind="article", url=normalized, biz=biz, mid=mid, idx=idx, sn=sn
        )
    raise InputError(f"无法识别微信链接类型: {url}")


_ARTICLE_EXTRACT_JS = r"""
(() => {
  const textOf = (selector) => {
    const node = document.querySelector(selector);
    return node ? (node.innerText || node.textContent || '').trim() : '';
  };
  const meta = (name) => {
    const node = document.querySelector('meta[property="' + name + '"], meta[name="' + name + '"]');
    return node ? (node.content || '').trim() : '';
  };
  const scripts = Array.from(document.scripts || [])
    .map((node) => node.textContent || '')
    .join('\n');
  const patterns = {
    biz: /(?:var\s+)?(?:__biz|biz)\s*=\s*["']([^"']+)["']/,
    mid: /(?:var\s+)?(?:mid|appmsgid)\s*=\s*["']?([0-9]+)["']?/,
    idx: /(?:var\s+)?(?:idx|itemidx)\s*=\s*["']?([0-9]+)["']?/,
    sn: /(?:var\s+)?sn\s*=\s*["']([^"']+)["']/,
    published: /(?:var\s+)?(?:ct|create_time)\s*=\s*["']?([0-9]{9,13})["']?/,
    cover: /(?:var\s+)?msg_cdn_url\s*=\s*["']([^"']+)["']/
  };
  const found = {};
  for (const [key, pattern] of Object.entries(patterns)) {
    const match = scripts.match(pattern);
    found[key] = match ? match[1] : '';
  }
  const content = document.querySelector('#js_content, .rich_media_content');
  const title =
    textOf('#activity-name') ||
    textOf('.rich_media_title') ||
    meta('og:title') ||
    meta('twitter:title') ||
    (document.title || '').replace(/\s*[-|_]\s*微信公众平台\s*$/, '').trim();
  const accountName =
    textOf('#js_name') ||
    textOf('.rich_media_meta_nickname') ||
    meta('og:site_name') ||
    '';
  const author =
    textOf('#js_author_name') ||
    meta('author') ||
    '';
  // Prefer the numeric creation timestamp from the page script. The visible
  // publish_time is localized (for example "Nov 10, 2026, 5:00 PM") and is
  // only a fallback when the script timestamp is unavailable.
  const published =
    found.published ||
    textOf('#publish_time') ||
    meta('article:published_time') ||
    '';
  const cover =
    meta('og:image') ||
    meta('twitter:image') ||
    found.cover ||
    '';
  return {
    title: title,
    account_name: accountName,
    author: author,
    published_raw: published,
    cover_url: cover,
    biz: found.biz,
    mid: found.mid,
    idx: found.idx,
    sn: found.sn,
    url: location.href,
    content_html: content ? content.innerHTML : '',
    body_text: document.body ? (document.body.innerText || '') : ''
  };
})()
"""


_HISTORY_EXTRACT_JS = r"""
(() => {
  const textOf = (node) => node ? (node.innerText || node.textContent || '').trim() : '';
  const absolute = (url) => {
    try { return new URL(url, location.href).href; } catch (error) { return ''; }
  };
  const normalize = (url) => url.replace(/&amp;/g, '&');
  const items = [];
  const seen = new Set();
  const push = (item) => {
    if (!item || !item.url) return;
    const url = normalize(absolute(item.url));
    if (!url || seen.has(url)) return;
    seen.add(url);
    items.push({
      url: url,
      title: (item.title || '').trim(),
      date: String(item.date || ''),
      cover_url: normalize(absolute(item.cover_url || '')),
      account_name: (item.account_name || '').trim()
    });
  };

  try {
    let messageList = null;
    if (typeof msgList !== 'undefined') {
      messageList = msgList;
      if (typeof messageList === 'string') messageList = JSON.parse(messageList);
    }
    const records = (messageList && messageList.list) || [];
    for (const record of records) {
      const common = record.comm_msg_info || {};
      const app = record.app_msg_ext_info;
      if (!app) continue;
      const date = common.datetime || common.ts || '';
      const accountName = app.nickname || common.nickname || '';
      push({
        url: app.content_url,
        title: app.title,
        date: date,
        cover_url: app.cover,
        account_name: accountName
      });
      for (const child of (app.multi_app_msg_item_list || [])) {
        push({
          url: child.content_url,
          title: child.title,
          date: date,
          cover_url: child.cover,
          account_name: accountName
        });
      }
    }
  } catch (error) {}

  const selectors = '.weui_media_box.appmsg, .appmsg, li.msg_item';
  for (const node of document.querySelectorAll(selectors)) {
    const anchors = Array.from(node.querySelectorAll('a[href]')).filter((anchor) => {
      try {
        const parsed = new URL(anchor.href, location.href);
        return parsed.hostname === 'mp.weixin.qq.com' &&
          (parsed.pathname === '/s' || parsed.pathname.startsWith('/s/'));
      } catch (error) { return false; }
    });
    for (const anchor of anchors) {
      const titleNode = node.querySelector('h2, h3, .weui_media_title, .msg_title');
      const dateNode = node.querySelector('.weui_media_extra_info, .msg_date, .date');
      const image = node.querySelector('img');
      push({
        url: anchor.href,
        title: textOf(titleNode) || textOf(anchor),
        date: textOf(dateNode),
        cover_url: image ? (image.getAttribute('data-src') || image.src) : '',
        account_name: ''
      });
    }
  }

  const scripts = Array.from(document.scripts || [])
    .map((node) => node.textContent || '')
    .join('\n');
  const bizMatch = scripts.match(/(?:var\s+)?(?:__biz|biz)\s*=\s*["']([^"']+)["']/);
  const accountName =
    textOf(document.querySelector('#js_name')) ||
    textOf(document.querySelector('.profile_nickname')) ||
    (items.length ? items[0].account_name : '');
  return {
    account_name: accountName,
    biz: bizMatch ? bizMatch[1] : '',
    items: items,
    body_text: document.body ? (document.body.innerText || '') : '',
    url: location.href
  };
})()
"""


class WechatAdapter:
    """Resolve accounts and extract articles through page-level CDP calls."""

    def __init__(
        self,
        page: CDPConnection,
        *,
        load_timeout: float = 20.0,
        request_interval_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.page = page
        self.load_timeout = load_timeout
        self.request_interval_seconds = request_interval_seconds
        self.sleep = sleep

    def _check_challenge(
        self, data: dict[str, Any], *, has_expected_content: bool
    ) -> None:
        text = str(data.get("body_text", "") or "")
        url = str(data.get("url", "") or "")
        is_verify_url = "/mp/verify" in url
        has_challenge_text = any(pattern in text for pattern in _CHALLENGE_PATTERNS)
        if is_verify_url or (has_challenge_text and not has_expected_content):
            raise AuthRequiredError(
                "微信页面要求登录或人工验证，请在打开的 Chrome 中完成操作后重试"
            )

    def _read_article_page(self, url: str) -> dict[str, Any]:
        self.page.navigate(url)
        self.page.wait_document_ready(timeout=self.load_timeout)
        try:
            self.page.wait_until(
                "!!document.querySelector('#js_content, .rich_media_content')",
                timeout=self.load_timeout,
            )
        except Exception:
            # The structured extraction below produces the authoritative error.
            pass
        data = self.page.evaluate(_ARTICLE_EXTRACT_JS)
        if not isinstance(data, dict):
            raise ArticleParseError("微信文章页返回了无效内容")
        self._check_challenge(data, has_expected_content=bool(data.get("content_html")))
        if not data.get("content_html"):
            raise ArticleParseError("未找到微信文章正文，可能页面结构已变化或文章不可访问")
        return data

    def _build_article_ref(
        self,
        data: dict[str, Any],
        *,
        account: AccountRef,
        fallback: ArticleRef | None = None,
    ) -> ArticleRef:
        current_url = str(data.get("url") or (fallback.url if fallback else ""))
        biz = str(data.get("biz") or account.external_id)
        mid = str(data.get("mid") or (fallback.external_id if fallback else ""))
        idx = str(data.get("idx") or "")
        sn = str(data.get("sn") or "")
        canonical = canonicalize_url(current_url)
        if fallback and not (mid and idx):
            identity = fallback.external_id
        else:
            identity = article_external_id(
                biz=biz, mid=mid, idx=idx, sn=sn, canonical_url=canonical
            )
        published = parse_published_at(data.get("published_raw"))
        if published is None and fallback is not None:
            published = fallback.published_at
        return ArticleRef(
            external_id=identity,
            title=str(data.get("title") or (fallback.title if fallback else "无标题")),
            url=current_url,
            canonical_url=canonical,
            published_at=published,
            author=str(data.get("author") or (fallback.author if fallback else "")),
            cover_url=str(data.get("cover_url") or (fallback.cover_url if fallback else "")),
        )

    def resolve_account(self, url: str, *, name_hint: str = "") -> AccountRef:
        info = parse_wechat_url(url)
        if info.kind == "article":
            data = self._read_article_page(info.url)
            biz = str(data.get("biz") or info.biz)
            name = str(data.get("account_name") or name_hint or "未命名公众号")
        else:
            history_data = self._read_history_page(info.url)
            biz = str(history_data.get("biz") or info.biz)
            name = str(history_data.get("account_name") or name_hint or "未命名公众号")
        if not biz:
            raise ArticleParseError("无法从微信页面解析公众号 __biz 标识")
        return AccountRef(
            platform="wechat",
            name=name.strip() or "未命名公众号",
            external_id=biz,
            source_url=info.url,
        )

    def _history_url(self, account: AccountRef, fallback_url: str = "") -> str:
        info = parse_wechat_url(fallback_url or account.source_url)
        if info.kind == "profile" and info.biz:
            return info.url
        query = urlencode({"action": "home", "__biz": account.external_id, "scene": "124"})
        return f"{WECHAT_PROFILE_URL}?{query}#wechat_redirect"

    def _extract_history_data(self) -> dict[str, Any]:
        data = self.page.evaluate(_HISTORY_EXTRACT_JS)
        if not isinstance(data, dict):
            raise ArticleParseError("微信公众号历史页返回了无效内容")
        items = data.get("items", [])
        self._check_challenge(
            data,
            has_expected_content=isinstance(items, list) and bool(items),
        )
        return data

    def _read_history_page(self, url: str) -> dict[str, Any]:
        self.page.navigate(url)
        self.page.wait_document_ready(timeout=self.load_timeout)
        try:
            self.page.wait_until(
                "(() => {"
                "if (document.querySelector('.weui_media_box.appmsg, .appmsg, li.msg_item')) return true;"
                "try { return typeof msgList !== 'undefined' && !!msgList; } catch (e) { return false; }"
                "})()",
                timeout=self.load_timeout,
            )
        except Exception:
            pass
        return self._extract_history_data()

    def _load_more(self) -> bool:
        expression = r"""
        (() => {
          const buttons = Array.from(document.querySelectorAll('button, a, div'));
          const button = buttons.find((node) => {
            const text = (node.innerText || node.textContent || '').trim();
            return text === '加载更多' || text === '查看更多' || text === '点击查看更多';
          });
          if (button) { button.click(); return true; }
          const before = window.scrollY;
          window.scrollTo(0, document.body.scrollHeight);
          return window.scrollY !== before;
        })()
        """
        return bool(self.page.evaluate(expression))

    def list_articles(self, account: AccountRef, *, limit: int) -> list[ArticleRef]:
        if limit < 1:
            raise InputError("抓取条数必须大于 0")
        history_url = self._history_url(account)
        data = self._read_history_page(history_url)
        attempts_without_progress = 0
        last_count = 0

        while True:
            raw_items = data.get("items", [])
            if not isinstance(raw_items, list):
                raw_items = []
            ordered: list[ArticleRef] = []
            seen: set[str] = set()
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                item_url = str(item.get("url", "") or "")
                if not item_url:
                    continue
                try:
                    info = parse_wechat_url(item_url)
                except InputError:
                    continue
                if info.kind != "article":
                    continue
                canonical = canonicalize_url(item_url)
                if canonical in seen:
                    continue
                seen.add(canonical)
                article_id = article_external_id(
                    biz=info.biz or account.external_id,
                    mid=info.mid,
                    idx=info.idx,
                    sn=info.sn,
                    canonical_url=canonical,
                )
                ordered.append(
                    ArticleRef(
                        external_id=article_id,
                        title=str(item.get("title") or "无标题"),
                        url=item_url,
                        canonical_url=canonical,
                        published_at=parse_published_at(item.get("date")),
                        cover_url=str(item.get("cover_url") or ""),
                    )
                )
                if len(ordered) >= limit:
                    return ordered[:limit]

            if not self._load_more():
                break
            if len(raw_items) == last_count:
                attempts_without_progress += 1
            else:
                attempts_without_progress = 0
            last_count = len(raw_items)
            if attempts_without_progress >= 3:
                break
            self.sleep(min(self.request_interval_seconds, 1.5))
            # Loading more appends items to the current page. Re-navigating here
            # would reset the list, so poll the existing document instead.
            for _ in range(5):
                refreshed = self._extract_history_data()
                refreshed_items = refreshed.get("items", [])
                if isinstance(refreshed_items, list) and len(refreshed_items) > len(raw_items):
                    data = refreshed
                    break
                self.sleep(0.25)

        if not ordered:
            raise ArticleParseError("公众号历史列表为空或无法解析文章链接")
        return ordered[:limit]

    def fetch_article(self, account: AccountRef, article: ArticleRef) -> ArticlePayload:
        data = self._read_article_page(article.url)
        resolved = self._build_article_ref(data, account=account, fallback=article)
        return ArticlePayload(
            article=resolved,
            content_html=str(data.get("content_html") or ""),
            cover_url=str(data.get("cover_url") or resolved.cover_url),
        )
