"""Command-line interface for the crawler."""

from __future__ import annotations

import argparse
import logging
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from scripts.import_source import import_bundles

from .bundle import build_manifest
from .config import AppConfig, load_config
from .errors import BrowserError, ConfigError, CrawlerError, InputError
from .models import CrawlStatus, CrawlSummary
from .utils import SHANGHAI_TZ

LOGGER = logging.getLogger("llm-wiki-crawler")

_CRAWL_PLATFORM_PREFIXES = {"article", "douyin", "youtube", "channels", "auto"}


def _normalize_cli_argv(argv: list[str]) -> list[str]:
    """Drop legacy platform selectors from ``crawl`` invocations."""

    if not argv or argv[0] != "crawl":
        return argv
    rest = argv[1:]
    if not rest:
        return argv
    if rest[0] == "account":
        return ["crawl", "--account", *rest[1:]]
    if rest[0] in _CRAWL_PLATFORM_PREFIXES:
        return ["crawl", *rest[1:]]
    return argv


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须是整数") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("必须大于 0")
    return parsed


def _path_arg(value: str) -> Path:
    return Path(value).expanduser()


def _add_config_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        type=_path_arg,
        default=None,
        help="TOML 配置文件路径，默认读取当前目录 config.toml（若存在）",
    )


def _add_browser_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--port", type=_positive_int, default=None, help="Chrome CDP 调试端口")
    parser.add_argument(
        "--profile-dir", type=_path_arg, default=None, help="持久化 Chrome 用户目录"
    )
    parser.add_argument(
        "--launch-chrome",
        action="store_true",
        default=None,
        help="找不到可附加的 Chrome 时启动独立 Chrome；默认绝不启动新实例",
    )


def _add_wiki_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--wiki-root",
        type=_path_arg,
        default=None,
        help="已初始化的 LLM Wiki 根目录；下载后自动入库、转录并生成待编译页面",
    )
    parser.add_argument(
        "--asr-model",
        default="base",
        help="视频转录模型，默认 base",
    )
    parser.add_argument(
        "--asr-language",
        default="zh",
        help="视频转录语言，默认 zh",
    )
    parser.add_argument(
        "--asr-executable",
        "--faster-whisper",
        dest="asr_executable",
        default="faster-whisper",
        help="转录命令行工具；默认 faster-whisper，并自动回退到 whisper/mlx_whisper",
    )
    parser.add_argument(
        "--no-transcribe",
        action="store_true",
        help="写入 Wiki 但跳过视频转录",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="llm-wiki-crawler",
        description="使用原生 CDP 抓取微信公众号内容并下载抖音、视频号、YouTube 视频或图文",
    )
    parser.add_argument("--version", action="version", version="llm-wiki-crawler 0.1.0")
    subparsers = parser.add_subparsers(dest="command", required=True)

    login = subparsers.add_parser("login", help="打开 Chrome 完成登录并保存会话")
    _add_config_option(login)
    _add_browser_options(login)

    crawl = subparsers.add_parser(
        "crawl",
        help="抓取文章、公众号或单篇媒体作品（直接传入 URL，自动识别平台）",
        epilog=(
            "示例：python3 -m scripts.crawler crawl 'https://mp.weixin.qq.com/s/...'；"
            "python3 -m scripts.crawler crawl 'https://youtu.be/...'；"
            "python3 -m scripts.crawler crawl --account 'https://mp.weixin.qq.com/mp/profile_ext?...'"
        ),
    )
    crawl.add_argument(
        "urls",
        nargs="*",
        help="内容 URL 或分享文案；account 模式省略时读取配置文件账号",
    )
    _add_config_option(crawl)
    _add_browser_options(crawl)
    crawl.add_argument(
        "--account",
        action="store_true",
        help="按公众号主页历史列表批量抓取",
    )
    crawl.add_argument("--output", type=_path_arg, default=None, help="输出根目录")
    crawl.add_argument(
        "--limit",
        type=_positive_int,
        default=None,
        help="account 模式扫描最近 N 条",
    )
    crawl.add_argument("--force", action="store_true", help="覆盖已存在目录")
    crawl.add_argument(
        "--non-interactive",
        action="store_true",
        help="遇到登录/验证时立即失败，不等待人工处理",
    )
    _add_wiki_options(crawl)

    sync = subparsers.add_parser("sync", help="按 YAML 配置同步平台主页最新内容")
    sync_subparsers = sync.add_subparsers(dest="sync_target", required=True)
    douyin_sync = sync_subparsers.add_parser(
        "douyin", help="同步抖音主页最新的 N 条内容"
    )
    douyin_sync.add_argument(
        "--profiles",
        type=_path_arg,
        default=None,
        help="抖音主页 YAML 配置文件；默认使用当前目录或 scripts/crawler/douyin.yml",
    )
    _add_config_option(douyin_sync)
    _add_browser_options(douyin_sync)
    douyin_sync.add_argument("--output", type=_path_arg, default=None, help="输出根目录")
    douyin_sync.add_argument("--limit", type=_positive_int, default=None, help="覆盖主页同步条数")
    douyin_sync.add_argument("--force", action="store_true", help="覆盖已存在的视频目录")
    douyin_sync.add_argument(
        "--non-interactive",
        action="store_true",
        help="遇到登录/验证时立即失败，不等待人工处理",
    )
    _add_wiki_options(douyin_sync)
    return parser


def _config_from_args(args: argparse.Namespace) -> AppConfig:
    config = load_config(args.config)
    output_dir = args.output.expanduser().resolve() if getattr(args, "output", None) else None
    profile_dir = (
        args.profile_dir.expanduser().resolve() if getattr(args, "profile_dir", None) else None
    )
    return config.with_overrides(
        output_dir=output_dir,
        debug_port=getattr(args, "port", None),
        profile_dir=profile_dir,
        limit=getattr(args, "limit", None),
        launch_if_missing=getattr(args, "launch_chrome", None),
    )


def _print_summary(summary: CrawlSummary) -> None:
    for item in summary.results:
        status = {
            "success": "成功",
            "skipped": "跳过",
            "failed": "失败",
        }[item.status.value]
        line = f"[{status}] {item.title}"
        if item.path:
            line += f" -> {item.path}"
        if item.error:
            line += f": {item.error}"
        print(line)
        for warning in item.warnings:
            print(f"  [告警] {warning}")
    print(
        "汇总: "
        f"success={summary.success_count}, "
        f"skipped={summary.skipped_count}, "
        f"failed={summary.failed_count}, "
        f"warnings={summary.warning_count}"
    )


@dataclass(frozen=True)
class WikiRun:
    root: Path
    batch_dir: Path


def _prepare_wiki(args: argparse.Namespace) -> WikiRun | None:
    root = getattr(args, "wiki_root", None)
    if root is None:
        return None
    if getattr(args, "output", None) is not None:
        raise InputError("--wiki-root 与 --output 不能同时使用")
    resolved = root.expanduser().resolve(strict=False)
    required = (
        resolved / "AGENTS.md",
        resolved / "raw",
        resolved / "wiki" / "index.md",
        resolved / "wiki" / "log.md",
    )
    missing = [path for path in required if not path.exists()]
    if missing:
        raise InputError(
            "知识库目录尚未初始化或结构不完整；请先运行 init_wiki.py --root "
            f"{resolved}。缺少: " + ", ".join(str(path) for path in missing)
        )
    batch_id = (
        datetime.now(tz=SHANGHAI_TZ).strftime("%Y%m%dT%H%M%S")
        + "-"
        + uuid.uuid4().hex[:8]
    )
    batch_dir = resolved / ".inbox" / "crawler" / batch_id
    batch_dir.mkdir(parents=True, exist_ok=True)
    return WikiRun(root=resolved, batch_dir=batch_dir)


def _finish_run(
    args: argparse.Namespace,
    summary: CrawlSummary,
    wiki_run: WikiRun | None,
) -> int:
    for item in summary.results:
        if item.status not in {CrawlStatus.SUCCESS, CrawlStatus.SKIPPED} or not item.path:
            continue
        try:
            build_manifest(Path(item.path))
        except Exception as exc:
            item.warnings.append(f"bundle.json 生成失败: {exc}")

    _print_summary(summary)
    import_failed = False
    if wiki_run is not None and (summary.success_count or summary.skipped_count):
        try:
            report, import_exit_code = import_bundles(
                wiki_run.root,
                wiki_run.batch_dir,
                move=True,
                asr_model=getattr(args, "asr_model", "base"),
                asr_language=getattr(args, "asr_language", "zh"),
                asr_executable=getattr(args, "asr_executable", "faster-whisper"),
                no_transcribe=bool(getattr(args, "no_transcribe", False)),
            )
            for item in report["results"]:
                print(f"[{item['status']}] {item.get('source_key') or item.get('bundle')}")
                if item.get("source_page"):
                    print(f"  来源页: {item['source_page']}")
                if item.get("queue"):
                    print(f"  编译队列: {item['queue']}")
                if item.get("error"):
                    print(f"  错误: {item['error']}")
                if item.get("transcript_error"):
                    print(f"  转录告警: {item['transcript_error']}")
            print(
                "入库汇总: "
                f"imported={report['imported']}, "
                f"skipped={report['skipped']}, failed={report['failed']}"
            )
            import_failed = import_exit_code != 0
        except (CrawlerError, ValueError) as exc:
            import_failed = True
            print(f"错误: {exc}", file=sys.stderr)
            print(f"来源包保留在: {wiki_run.batch_dir}", file=sys.stderr)
    return 1 if summary.has_failures or import_failed else 0


def _classify_auto_sources(
    urls: list[str],
) -> tuple[
    list[str],
    list[str],
    list[tuple[str, str]],
    list[str],
    list[str],
]:
    """Split direct URLs into platform-specific groups."""

    from .platforms.douyin import parse_douyin_url
    from .platforms.wechat import parse_wechat_url
    from .platforms.wechat_channels import parse_channels_url
    from .platforms.youtube import parse_youtube_url

    channels: list[str] = []
    articles: list[str] = []
    profiles: list[tuple[str, str]] = []
    douyin: list[str] = []
    youtube: list[str] = []

    for raw in urls:
        try:
            channels.append(parse_channels_url(raw).url)
            continue
        except InputError:
            pass

        try:
            info = parse_wechat_url(raw)
        except InputError:
            pass
        else:
            if info.kind == "article":
                articles.append(raw)
            else:
                profiles.append((raw, ""))
            continue

        try:
            youtube.append(parse_youtube_url(raw).url)
            continue
        except InputError:
            pass

        try:
            douyin.append(parse_douyin_url(raw).url)
            continue
        except InputError as exc:
            raise InputError(
                "无法识别链接（支持微信公众号、视频号、抖音和 YouTube）: "
                f"{raw}"
            ) from exc

    return channels, articles, profiles, douyin, youtube


def _validated_account_sources(
    args: argparse.Namespace, config: AppConfig
) -> list[tuple[str, str]]:
    from .platforms.wechat import parse_wechat_url

    if args.urls:
        sources = [(url, "") for url in args.urls]
    else:
        sources = [(account.url, account.name) for account in config.wechat.accounts]
    if not sources:
        raise InputError("未提供公众号 URL，配置文件中也没有 [[wechat.accounts]] 条目")
    for url, _ in sources:
        parse_wechat_url(url)
    return sources


def _run(args: argparse.Namespace) -> int:
    wiki_run = _prepare_wiki(args)
    if wiki_run is not None:
        args.output = wiki_run.batch_dir
    config = _config_from_args(args)
    if args.command == "login":
        from .browser.chrome import ChromeBrowser

        with ChromeBrowser(config.browser) as browser:
            with browser.page("https://mp.weixin.qq.com/"):
                print("Chrome 已打开。请完成登录或必要验证，然后回到此终端按回车。")
                input()
        print("登录会话已保存。")
        return 0

    if args.command == "sync":
        from .browser.chrome import ChromeBrowser
        from .crawler import DouyinCrawler
        from .douyin_sync_config import load_douyin_sync_config
        from .platforms.douyin import DouyinAdapter, DouyinProfileAdapter
        from .storage import VideoStore

        profiles_path = args.profiles
        if profiles_path is None:
            package_config = Path(__file__).resolve().parent / "douyin.yml"
            profiles_path = package_config if package_config.is_file() else Path("douyin.yml")
        sync_config = load_douyin_sync_config(profiles_path)
        output_dir = (
            args.output.expanduser().resolve()
            if args.output is not None
            else sync_config.output_dir
        )
        config = config.with_overrides(output_dir=output_dir)
        sources = [
            (
                profile.name,
                profile.url,
                args.limit if args.limit is not None else profile.limit,
            )
            for profile in sync_config.profiles
        ]
        with ChromeBrowser(config.browser) as browser:
            with browser.page() as page:
                video_adapter = DouyinAdapter(
                    page,
                    load_timeout=config.douyin.page_timeout_seconds,
                )
                profile_adapter = DouyinProfileAdapter(
                    page,
                    load_timeout=config.douyin.page_timeout_seconds,
                )
                crawler = DouyinCrawler(
                    page=page,
                    adapter=video_adapter,
                    profile_adapter=profile_adapter,
                    store=VideoStore(config.storage.output_dir),
                    config=config.douyin,
                    non_interactive=args.non_interactive,
                )
                summary = crawler.crawl_profiles(sources, force=args.force)
        return _finish_run(args, summary, wiki_run)

    if args.account:
        from .browser.chrome import ChromeBrowser
        from .crawler import WechatCrawler
        from .platforms.wechat import WechatAdapter
        from .storage import ArticleStore

        sources = _validated_account_sources(args, config)
        with ChromeBrowser(config.browser) as browser:
            with browser.page() as page:
                adapter = WechatAdapter(
                    page,
                    request_interval_seconds=config.wechat.request_interval_seconds,
                )
                crawler = WechatCrawler(
                    page=page,
                    adapter=adapter,
                    store=ArticleStore(config.storage.output_dir),
                    config=config.wechat,
                    non_interactive=args.non_interactive,
                )
                summary = crawler.crawl_accounts(
                    sources,
                    limit=config.wechat.default_limit,
                    force=args.force,
                )
        return _finish_run(args, summary, wiki_run)

    if not args.urls:
        raise InputError("未提供要抓取的 URL")

    (
        channels_urls,
        article_urls,
        profile_sources,
        douyin_urls,
        youtube_urls,
    ) = _classify_auto_sources(args.urls)
    summary = CrawlSummary()

    if youtube_urls:
        from .crawler import YoutubeCrawler
        from .platforms.youtube import YoutubeAdapter
        from .storage import VideoStore

        adapter = YoutubeAdapter(
            yt_dlp_path=config.youtube.yt_dlp_path,
            timeout=config.youtube.metadata_timeout_seconds,
        )
        crawler = YoutubeCrawler(
            adapter=adapter,
            store=VideoStore(config.storage.output_dir),
            config=config.youtube,
        )
        summary.results.extend(
            crawler.crawl_videos(youtube_urls, force=args.force).results
        )

    if channels_urls or article_urls or profile_sources or douyin_urls:
        from .browser.chrome import ChromeBrowser
        from .crawler import (
            DouyinCrawler,
            WechatChannelsCrawler,
            WechatCrawler,
        )
        from .platforms.douyin import DouyinAdapter
        from .platforms.wechat import WechatAdapter
        from .platforms.wechat_channels import WechatChannelsAdapter
        from .storage import ArticleStore, VideoStore

        with ChromeBrowser(config.browser) as browser:
            if channels_urls:
                with browser.page() as page:
                    adapter = WechatChannelsAdapter(
                        page,
                        load_timeout=config.channels.page_timeout_seconds,
                        network_idle_seconds=config.channels.network_idle_seconds,
                    )
                    crawler = WechatChannelsCrawler(
                        page=page,
                        adapter=adapter,
                        store=VideoStore(config.storage.output_dir),
                        config=config.channels,
                        non_interactive=args.non_interactive,
                    )
                    summary.results.extend(
                        crawler.crawl_videos(
                            channels_urls, force=args.force
                        ).results
                    )

            if douyin_urls:
                with browser.page() as page:
                    adapter = DouyinAdapter(
                        page,
                        load_timeout=config.douyin.page_timeout_seconds,
                    )
                    crawler = DouyinCrawler(
                        page=page,
                        adapter=adapter,
                        store=VideoStore(config.storage.output_dir),
                        config=config.douyin,
                        non_interactive=args.non_interactive,
                    )
                    summary.results.extend(
                        crawler.crawl_videos(
                            douyin_urls, force=args.force
                        ).results
                    )

            if article_urls or profile_sources:
                with browser.page() as page:
                    adapter = WechatAdapter(
                        page,
                        request_interval_seconds=config.wechat.request_interval_seconds,
                    )
                    crawler = WechatCrawler(
                        page=page,
                        adapter=adapter,
                        store=ArticleStore(config.storage.output_dir),
                        config=config.wechat,
                        non_interactive=args.non_interactive,
                    )
                    if article_urls:
                        summary.results.extend(
                            crawler.crawl_articles(
                                article_urls, force=args.force
                            ).results
                        )
                    if profile_sources:
                        summary.results.extend(
                            crawler.crawl_accounts(
                                profile_sources,
                                limit=config.wechat.default_limit,
                                force=args.force,
                            ).results
                        )

    return _finish_run(args, summary, wiki_run)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(_normalize_cli_argv(raw_argv))
    try:
        return _run(args)
    except (ConfigError, BrowserError, InputError, CrawlerError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2
    except ModuleNotFoundError as exc:
        print(
            f"缺少 crawler 运行依赖: {exc.name}\n"
            "请安装 scripts/crawler/requirements.txt 中的依赖后重试。",
            file=sys.stderr,
        )
        return 2
    except KeyboardInterrupt:
        print("已取消。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
