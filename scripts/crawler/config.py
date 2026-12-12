"""TOML configuration loading and validation."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

from .errors import ConfigError


@dataclass(frozen=True)
class StorageConfig:
    output_dir: Path = Path("output")


@dataclass(frozen=True)
class BrowserConfig:
    chrome_path: str = ""
    debug_port: int = 9222
    profile_dir: Path = Path(".data/chrome-profile")
    startup_timeout_seconds: float = 20.0
    # Attach to the user's already-running Chrome by default. Launching a
    # separate browser is opt-in because it does not reuse the user's session.
    launch_if_missing: bool = False


@dataclass(frozen=True)
class ConfiguredAccount:
    name: str
    url: str


@dataclass(frozen=True)
class WechatConfig:
    default_limit: int = 10
    request_interval_seconds: float = 1.0
    asset_timeout_seconds: float = 30.0
    max_asset_bytes: int = 200 * 1024 * 1024
    accounts: tuple[ConfiguredAccount, ...] = ()


@dataclass(frozen=True)
class DouyinConfig:
    request_interval_seconds: float = 0.5
    page_timeout_seconds: float = 20.0
    asset_timeout_seconds: float = 60.0
    max_asset_bytes: int = 512 * 1024 * 1024
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    transcode_timeout_seconds: float = 300.0
    use_ytdlp: bool = True
    yt_dlp_path: str = "yt-dlp"
    yt_dlp_format: str = "bv*+ba/b"
    fallback_to_cdp: bool = True


@dataclass(frozen=True)
class YoutubeConfig:
    request_interval_seconds: float = 0.5
    metadata_timeout_seconds: float = 60.0
    download_timeout_seconds: float = 900.0
    max_asset_bytes: int = 4 * 1024 * 1024 * 1024
    yt_dlp_path: str = "yt-dlp"
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    format: str = (
        "bv*[vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
    )


@dataclass(frozen=True)
class ChannelsConfig:
    request_interval_seconds: float = 0.5
    page_timeout_seconds: float = 20.0
    network_idle_seconds: float = 1.0
    asset_timeout_seconds: float = 120.0
    max_asset_bytes: int = 4 * 1024 * 1024 * 1024
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    transcode_timeout_seconds: float = 600.0
    decrypt_bytes: int = 131072


@dataclass(frozen=True)
class AppConfig:
    storage: StorageConfig = field(default_factory=StorageConfig)
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    wechat: WechatConfig = field(default_factory=WechatConfig)
    douyin: DouyinConfig = field(default_factory=DouyinConfig)
    youtube: YoutubeConfig = field(default_factory=YoutubeConfig)
    channels: ChannelsConfig = field(default_factory=ChannelsConfig)
    config_path: Path | None = None

    def with_overrides(
        self,
        *,
        output_dir: Path | None = None,
        debug_port: int | None = None,
        profile_dir: Path | None = None,
        limit: int | None = None,
        launch_if_missing: bool | None = None,
    ) -> "AppConfig":
        storage = (
            replace(self.storage, output_dir=output_dir)
            if output_dir is not None
            else self.storage
        )
        browser = replace(
            self.browser,
            debug_port=debug_port if debug_port is not None else self.browser.debug_port,
            profile_dir=profile_dir if profile_dir is not None else self.browser.profile_dir,
            launch_if_missing=(
                launch_if_missing
                if launch_if_missing is not None
                else self.browser.launch_if_missing
            ),
        )
        wechat = (
            replace(self.wechat, default_limit=limit)
            if limit is not None
            else self.wechat
        )
        return replace(self, storage=storage, browser=browser, wechat=wechat)


def _as_table(value: Any, section: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"配置项 {section} 必须是表")
    return value


def _as_int(value: Any, name: str, *, minimum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"配置项 {name} 必须是整数") from exc
    if parsed < minimum:
        raise ConfigError(f"配置项 {name} 必须大于等于 {minimum}")
    return parsed


def _as_float(value: Any, name: str, *, minimum: float = 0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"配置项 {name} 必须是数字") from exc
    if parsed < minimum:
        raise ConfigError(f"配置项 {name} 必须大于等于 {minimum}")
    return parsed


def _as_bool(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in {"true", "false"}:
        return value.lower() == "true"
    raise ConfigError(f"配置项 {name} 必须是布尔值")


def _resolve_path(value: Any, base_dir: Path, default: Path) -> Path:
    path = Path(str(value)) if value not in (None, "") else default
    if not path.is_absolute():
        path = base_dir / path
    return path.expanduser().resolve()


def load_config(path: Path | None = None) -> AppConfig:
    """Load config.toml when present and apply a strict, documented schema."""

    explicit = path is not None
    if path is None:
        candidates = (
            Path.cwd() / "config.toml",
            Path(__file__).resolve().parent / "config.toml",
        )
        config_path = next(
            (candidate for candidate in candidates if candidate.is_file()),
            candidates[0],
        )
    else:
        config_path = path.expanduser()
    if not config_path.is_absolute():
        config_path = (Path.cwd() / config_path).resolve()
    if not config_path.exists():
        if explicit:
            raise ConfigError(f"配置文件不存在: {config_path}")
        return AppConfig()

    try:
        with config_path.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"无法读取配置文件 {config_path}: {exc}") from exc

    base_dir = config_path.parent
    storage_raw = _as_table(raw.get("storage"), "storage")
    browser_raw = _as_table(raw.get("browser"), "browser")
    wechat_raw = _as_table(raw.get("wechat"), "wechat")
    douyin_raw = _as_table(raw.get("douyin"), "douyin")
    youtube_raw = _as_table(raw.get("youtube"), "youtube")
    channels_raw = _as_table(raw.get("channels"), "channels")

    output_dir = _resolve_path(
        storage_raw.get("output_dir"), base_dir, Path("output")
    )
    profile_value = browser_raw.get("profile_dir", ".data/chrome-profile")
    profile_dir = _resolve_path(profile_value, base_dir, Path(".data/chrome-profile"))
    chrome_path = str(browser_raw.get("chrome_path", "") or "")

    accounts_raw = wechat_raw.get("accounts", [])
    if not isinstance(accounts_raw, list):
        raise ConfigError("配置项 wechat.accounts 必须是数组")
    accounts: list[ConfiguredAccount] = []
    for index, item in enumerate(accounts_raw):
        if not isinstance(item, dict):
            raise ConfigError(f"wechat.accounts[{index}] 必须是表")
        url = str(item.get("url", "") or "").strip()
        if not url:
            raise ConfigError(f"wechat.accounts[{index}].url 不能为空")
        name = str(item.get("name", "") or "").strip() or f"公众号 {index + 1}"
        accounts.append(ConfiguredAccount(name=name, url=url))

    browser = BrowserConfig(
        chrome_path=chrome_path,
        debug_port=_as_int(
            browser_raw.get("debug_port", 9222), "browser.debug_port", minimum=1
        ),
        profile_dir=profile_dir,
        startup_timeout_seconds=_as_float(
            browser_raw.get("startup_timeout_seconds", 20),
            "browser.startup_timeout_seconds",
            minimum=1,
        ),
        launch_if_missing=_as_bool(
            browser_raw.get("launch_if_missing", False),
            "browser.launch_if_missing",
        ),
    )
    if browser.debug_port > 65535:
        raise ConfigError("配置项 browser.debug_port 必须小于等于 65535")

    wechat = WechatConfig(
        default_limit=_as_int(
            wechat_raw.get("default_limit", 10), "wechat.default_limit", minimum=1
        ),
        request_interval_seconds=_as_float(
            wechat_raw.get("request_interval_seconds", 1.0),
            "wechat.request_interval_seconds",
        ),
        asset_timeout_seconds=_as_float(
            wechat_raw.get("asset_timeout_seconds", 30),
            "wechat.asset_timeout_seconds",
            minimum=1,
        ),
        max_asset_bytes=_as_int(
            wechat_raw.get("max_asset_bytes", 200 * 1024 * 1024),
            "wechat.max_asset_bytes",
            minimum=1,
        ),
        accounts=tuple(accounts),
    )
    douyin = DouyinConfig(
        request_interval_seconds=_as_float(
            douyin_raw.get("request_interval_seconds", 0.5),
            "douyin.request_interval_seconds",
        ),
        page_timeout_seconds=_as_float(
            douyin_raw.get("page_timeout_seconds", 20),
            "douyin.page_timeout_seconds",
            minimum=1,
        ),
        asset_timeout_seconds=_as_float(
            douyin_raw.get("asset_timeout_seconds", 60),
            "douyin.asset_timeout_seconds",
            minimum=1,
        ),
        max_asset_bytes=_as_int(
            douyin_raw.get("max_asset_bytes", 512 * 1024 * 1024),
            "douyin.max_asset_bytes",
            minimum=1,
        ),
        ffmpeg_path=str(douyin_raw.get("ffmpeg_path", "ffmpeg") or "ffmpeg"),
        ffprobe_path=str(douyin_raw.get("ffprobe_path", "ffprobe") or "ffprobe"),
        transcode_timeout_seconds=_as_float(
            douyin_raw.get("transcode_timeout_seconds", 300),
            "douyin.transcode_timeout_seconds",
            minimum=1,
        ),
        use_ytdlp=_as_bool(
            douyin_raw.get("use_ytdlp", True),
            "douyin.use_ytdlp",
        ),
        yt_dlp_path=str(
            douyin_raw.get("yt_dlp_path", "yt-dlp") or "yt-dlp"
        ),
        yt_dlp_format=str(
            douyin_raw.get("yt_dlp_format", "bv*+ba/b") or "bv*+ba/b"
        ),
        fallback_to_cdp=_as_bool(
            douyin_raw.get("fallback_to_cdp", True),
            "douyin.fallback_to_cdp",
        ),
    )
    youtube = YoutubeConfig(
        request_interval_seconds=_as_float(
            youtube_raw.get("request_interval_seconds", 0.5),
            "youtube.request_interval_seconds",
        ),
        metadata_timeout_seconds=_as_float(
            youtube_raw.get("metadata_timeout_seconds", 60),
            "youtube.metadata_timeout_seconds",
            minimum=1,
        ),
        download_timeout_seconds=_as_float(
            youtube_raw.get("download_timeout_seconds", 900),
            "youtube.download_timeout_seconds",
            minimum=1,
        ),
        max_asset_bytes=_as_int(
            youtube_raw.get("max_asset_bytes", 4 * 1024 * 1024 * 1024),
            "youtube.max_asset_bytes",
            minimum=1,
        ),
        yt_dlp_path=str(youtube_raw.get("yt_dlp_path", "yt-dlp") or "yt-dlp"),
        ffmpeg_path=str(youtube_raw.get("ffmpeg_path", "ffmpeg") or "ffmpeg"),
        ffprobe_path=str(youtube_raw.get("ffprobe_path", "ffprobe") or "ffprobe"),
        format=str(
            youtube_raw.get(
                "format",
                "bv*[vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
            )
            or "bv*[vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
        ),
    )
    channels = ChannelsConfig(
        request_interval_seconds=_as_float(
            channels_raw.get("request_interval_seconds", 0.5),
            "channels.request_interval_seconds",
        ),
        page_timeout_seconds=_as_float(
            channels_raw.get("page_timeout_seconds", 20),
            "channels.page_timeout_seconds",
            minimum=1,
        ),
        network_idle_seconds=_as_float(
            channels_raw.get("network_idle_seconds", 1.0),
            "channels.network_idle_seconds",
        ),
        asset_timeout_seconds=_as_float(
            channels_raw.get("asset_timeout_seconds", 120),
            "channels.asset_timeout_seconds",
            minimum=1,
        ),
        max_asset_bytes=_as_int(
            channels_raw.get("max_asset_bytes", 4 * 1024 * 1024 * 1024),
            "channels.max_asset_bytes",
            minimum=1,
        ),
        ffmpeg_path=str(channels_raw.get("ffmpeg_path", "ffmpeg") or "ffmpeg"),
        ffprobe_path=str(channels_raw.get("ffprobe_path", "ffprobe") or "ffprobe"),
        transcode_timeout_seconds=_as_float(
            channels_raw.get("transcode_timeout_seconds", 600),
            "channels.transcode_timeout_seconds",
            minimum=1,
        ),
        decrypt_bytes=_as_int(
            channels_raw.get("decrypt_bytes", 131072),
            "channels.decrypt_bytes",
            minimum=0,
        ),
    )
    return AppConfig(
        storage=StorageConfig(output_dir=output_dir),
        browser=browser,
        wechat=wechat,
        douyin=douyin,
        youtube=youtube,
        channels=channels,
        config_path=config_path,
    )
