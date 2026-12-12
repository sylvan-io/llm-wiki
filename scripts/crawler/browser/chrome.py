"""Chrome discovery and CDP page targets, with attach-first lifecycle."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import requests

from ..config import BrowserConfig
from ..errors import BrowserError
from .cdp import CDPConnection


@dataclass(frozen=True)
class PageTarget:
    target_id: str
    session_id: str


def find_chrome(chrome_path: str = "") -> Path:
    if chrome_path:
        candidate = Path(chrome_path).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
        raise BrowserError(f"指定的 Chrome 不存在或不可执行: {candidate}")

    candidates: list[Path] = []
    if sys.platform == "darwin":
        candidates.extend(
            [
                Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
                Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            ]
        )
    elif sys.platform.startswith("win"):
        for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            root = os.environ.get(variable)
            if root:
                candidates.extend(
                    [
                        Path(root) / "Google/Chrome/Application/chrome.exe",
                        Path(root) / "Microsoft/Edge/Application/msedge.exe",
                    ]
                )
    else:
        for binary in (
            "google-chrome",
            "google-chrome-stable",
            "chromium",
            "chromium-browser",
        ):
            found = shutil.which(binary)
            if found:
                candidates.append(Path(found))

    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise BrowserError("未找到 Chrome，请在配置 browser.chrome_path 中指定可执行文件")


def _current_user_data_dirs() -> list[Path]:
    home = Path.home()
    if sys.platform == "darwin":
        root = home / "Library" / "Application Support"
        return [
            root / "Google" / "Chrome",
            root / "Chromium",
            root / "Microsoft Edge",
        ]
    if sys.platform.startswith("win"):
        local = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        return [
            local / "Google" / "Chrome" / "User Data",
            local / "Chromium" / "User Data",
            local / "Microsoft" / "Edge" / "User Data",
        ]
    config = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    return [
        config / "google-chrome",
        config / "chromium",
        config / "microsoft-edge",
    ]


class ChromeBrowser:
    """Use an existing logged-in Chrome, or opt into a separate process.

    The default attach-only behavior never starts Chrome. A temporary tab is
    created in the existing browser and closed after the crawl. The user's
    existing tabs are not navigated or closed.
    """

    def __init__(
        self,
        config: BrowserConfig,
        *,
        command_timeout: float = 30.0,
    ) -> None:
        self.config = config
        self.command_timeout = command_timeout
        self._process: subprocess.Popen[bytes] | None = None
        self._owns_process = False
        self._started = False
        self._actual_port = config.debug_port
        self._browser_ws_url = ""
        self._browser_connection: CDPConnection | None = None

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self._actual_port}"

    def _version_info(self) -> dict[str, object] | None:
        try:
            response = requests.get(f"{self.endpoint}/json/version", timeout=1)
            response.raise_for_status()
            data = response.json()
            return data if isinstance(data, dict) else None
        except (requests.RequestException, ValueError):
            return None

    def _browser_ws_from_active_port_file(self, path: Path) -> str:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return ""
        if len(lines) < 2:
            return ""
        try:
            port = int(lines[0].strip())
        except ValueError:
            return ""
        browser_path = lines[1].strip()
        if port != self.config.debug_port:
            return ""
        if not browser_path.startswith("/devtools/browser/"):
            return ""
        return f"ws://127.0.0.1:{port}{browser_path}"

    def _discover_existing_browser_ws(self) -> str:
        version = self._version_info()
        if version:
            websocket_url = str(version.get("webSocketDebuggerUrl", "") or "")
            if websocket_url.startswith(("ws://", "wss://")):
                return websocket_url
        for data_dir in _current_user_data_dirs():
            websocket_url = self._browser_ws_from_active_port_file(
                data_dir / "DevToolsActivePort"
            )
            if websocket_url:
                return websocket_url
        return ""

    def _active_ws_for_launched_profile(self) -> str:
        return self._browser_ws_from_active_port_file(
            self.config.profile_dir / "DevToolsActivePort"
        )

    def start(self) -> None:
        if self._started:
            return
        existing = self._discover_existing_browser_ws()
        if existing:
            self._browser_ws_url = existing
            self._owns_process = False
            self._started = True
            return

        if not self.config.launch_if_missing:
            raise BrowserError(
                "未找到已开启 DevTools 远程调试的 Chrome。当前默认只复用现有 Chrome，"
                "不会启动新实例。请先将 Chrome 以 "
                f"--remote-debugging-port={self.config.debug_port} 启动；"
                "如确实需要独立浏览器，请显式添加 --launch-chrome。"
            )

        chrome = find_chrome(self.config.chrome_path)
        self.config.profile_dir.mkdir(parents=True, exist_ok=True)
        command = [
            str(chrome),
            f"--remote-debugging-port={self.config.debug_port}",
            f"--user-data-dir={self.config.profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-blink-features=AutomationControlled",
            "--disable-component-update",
            "--window-size=1280,900",
            "about:blank",
        ]
        try:
            self._process = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise BrowserError(f"启动 Chrome 失败: {exc}") from exc

        deadline = time.monotonic() + self.config.startup_timeout_seconds
        while time.monotonic() < deadline:
            version = self._version_info()
            websocket_url = str((version or {}).get("webSocketDebuggerUrl", "") or "")
            if not websocket_url:
                websocket_url = self._active_ws_for_launched_profile()
            if websocket_url:
                self._browser_ws_url = websocket_url
                self._started = True
                self._owns_process = True
                return
            if self._process.poll() is not None:
                raise BrowserError(
                    f"Chrome 启动后立即退出，退出码 {self._process.returncode}"
                )
            time.sleep(0.25)
        self.stop()
        raise BrowserError("等待 Chrome 调试端口超时；请检查端口是否被其他程序占用")

    def stop(self) -> None:
        if self._browser_connection is not None:
            self._browser_connection.close()
            self._browser_connection = None
        process = self._process
        if process is not None and self._owns_process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        self._process = None
        self._owns_process = False
        self._started = False
        self._browser_ws_url = ""

    def __enter__(self) -> "ChromeBrowser":
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.stop()

    def _get_browser_connection(self) -> CDPConnection:
        if self._browser_connection is None:
            if not self._browser_ws_url:
                raise BrowserError("Chrome 浏览器级 CDP 地址尚未建立")
            self._browser_connection = CDPConnection(
                self._browser_ws_url, command_timeout=self.command_timeout
            )
        return self._browser_connection

    def create_page(self, url: str = "about:blank") -> PageTarget:
        if not self._started:
            self.start()
        connection = self._get_browser_connection()
        try:
            result = connection.call(
                "Target.createTarget",
                {"url": url, "background": False},
                timeout=10,
            )
            target_id = str(result.get("targetId", "") or "")
            if not target_id:
                raise BrowserError("Chrome 未返回新标签页的 target id")
            attached = connection.call(
                "Target.attachToTarget",
                {"targetId": target_id, "flatten": True},
                timeout=10,
            )
            session_id = str(attached.get("sessionId", "") or "")
            if not session_id:
                raise BrowserError("Chrome 未返回标签页的 CDP session id")
            return PageTarget(target_id=target_id, session_id=session_id)
        except BrowserError:
            raise
        except Exception as exc:
            raise BrowserError(f"在现有 Chrome 中创建临时标签页失败: {exc}") from exc

    def close_page(self, target: PageTarget) -> None:
        if self._browser_connection is None:
            return
        # Browser-level commands must not carry the target session id.
        self._browser_connection.session_id = ""
        try:
            self._browser_connection.call(
                "Target.closeTarget",
                {"targetId": target.target_id},
                timeout=5,
            )
        except Exception:
            pass

    @contextmanager
    def page(self, url: str = "about:blank") -> Iterator[CDPConnection]:
        target = self.create_page(url)
        connection = self._get_browser_connection()
        connection.session_id = target.session_id
        try:
            connection.call("Page.enable")
            connection.call("Runtime.enable")
            connection.call("Network.enable")
            yield connection
        finally:
            connection.session_id = ""
            self.close_page(target)
