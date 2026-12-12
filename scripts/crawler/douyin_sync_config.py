"""YAML configuration for syncing Douyin user homepages."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .errors import ConfigError, InputError
from .platforms.douyin import parse_douyin_profile_url


@dataclass(frozen=True)
class DouyinProfileSource:
    name: str
    url: str
    sec_uid: str
    limit: int = 10


@dataclass(frozen=True)
class DouyinSyncConfig:
    output_dir: Path
    profiles: tuple[DouyinProfileSource, ...]
    config_path: Path | None = None


def _positive_int(value: Any, name: str, *, default: int) -> int:
    if value is None or value == "":
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"配置项 {name} 必须是整数") from exc
    if parsed < 1:
        raise ConfigError(f"配置项 {name} 必须大于 0")
    return parsed


def load_douyin_sync_config(path: Path | None = None) -> DouyinSyncConfig:
    config_path = (path or Path("douyin.yml")).expanduser()
    if not config_path.is_absolute():
        config_path = (Path.cwd() / config_path).resolve()
    if not config_path.exists():
        raise ConfigError(f"抖音同步配置文件不存在: {config_path}")
    try:
        with config_path.open("r", encoding="utf-8") as handle:
            raw = yaml.safe_load(handle) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"无法读取抖音同步配置 {config_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("抖音同步配置根节点必须是对象")

    output_value = raw.get("output_dir", "output")
    output_dir = Path(str(output_value or "output")).expanduser()
    if not output_dir.is_absolute():
        output_dir = config_path.parent / output_dir
    output_dir = output_dir.resolve()

    number = raw.get("number", {})
    if number is None:
        number = {}
    if not isinstance(number, dict):
        raise ConfigError("配置项 number 必须是对象")
    default_limit = _positive_int(
        raw.get("limit", number.get("post")),
        "limit/number.post",
        default=10,
    )

    profiles_raw = raw.get("profiles")
    if profiles_raw is None:
        profiles_raw = raw.get("link", [])
    if isinstance(profiles_raw, (str, dict)):
        profiles_raw = [profiles_raw]
    if not isinstance(profiles_raw, list) or not profiles_raw:
        raise ConfigError("配置项 profiles 必须包含至少一个抖音主页地址")

    profiles: list[DouyinProfileSource] = []
    seen: set[str] = set()
    for index, item in enumerate(profiles_raw):
        if isinstance(item, str):
            item = {"url": item}
        if not isinstance(item, dict):
            raise ConfigError(f"profiles[{index}] 必须是字符串或对象")
        raw_url = str(item.get("url", "") or "").strip()
        if not raw_url:
            raise ConfigError(f"profiles[{index}].url 不能为空")
        try:
            info = parse_douyin_profile_url(raw_url)
        except InputError as exc:
            raise ConfigError(f"profiles[{index}].url 无效: {exc}") from exc
        if info.sec_uid in seen:
            continue
        seen.add(info.sec_uid)
        limit = _positive_int(
            item.get("limit"),
            f"profiles[{index}].limit",
            default=default_limit,
        )
        name = str(item.get("name", "") or "").strip() or f"抖音用户 {info.sec_uid[:8]}"
        profiles.append(
            DouyinProfileSource(
                name=name,
                url=info.url,
                sec_uid=info.sec_uid,
                limit=limit,
            )
        )

    if not profiles:
        raise ConfigError("抖音同步配置中没有有效主页地址")
    return DouyinSyncConfig(
        output_dir=output_dir,
        profiles=tuple(profiles),
        config_path=config_path,
    )
