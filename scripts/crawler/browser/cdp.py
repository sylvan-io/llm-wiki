"""A small synchronous Chrome DevTools Protocol client."""

from __future__ import annotations

import json
import time
from collections import deque
from typing import Any, Callable

from websocket import WebSocketTimeoutException, create_connection

from ..errors import CDPError


class CDPConnection:
    """Speak CDP over a page-target WebSocket.

    The crawler is intentionally single-threaded: commands are sent in order and
    events received while waiting for a response are buffered for later waits.
    """

    def __init__(self, websocket_url: str, *, command_timeout: float = 30.0) -> None:
        self.websocket_url = websocket_url
        self.command_timeout = command_timeout
        self._next_id = 1
        self._events: deque[dict[str, Any]] = deque()
        self._ws = create_connection(websocket_url, timeout=command_timeout)
        # Empty means browser-level commands. ChromeBrowser sets this to the
        # target session id returned by Target.attachToTarget while a tab is in
        # use.
        self.session_id = ""

    def close(self) -> None:
        try:
            self._ws.close()
        except Exception:
            pass

    def __enter__(self) -> "CDPConnection":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        command_id = self._next_id
        self._next_id += 1
        message = {"id": command_id, "method": method}
        if params is not None:
            message["params"] = params
        if self.session_id:
            message["sessionId"] = self.session_id
        try:
            self._ws.send(json.dumps(message, ensure_ascii=False))
        except Exception as exc:
            raise CDPError(f"发送 CDP 命令 {method} 失败: {exc}") from exc

        deadline = time.monotonic() + (timeout or self.command_timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CDPError(f"CDP 命令 {method} 超时")
            try:
                self._ws.settimeout(remaining)
                raw = self._ws.recv()
            except WebSocketTimeoutException as exc:
                raise CDPError(f"CDP 命令 {method} 超时") from exc
            except Exception as exc:
                raise CDPError(f"接收 CDP 命令 {method} 响应失败: {exc}") from exc
            if not raw:
                raise CDPError(f"CDP 连接已关闭，命令 {method} 未完成")
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise CDPError(f"CDP 返回了无效 JSON: {exc}") from exc

            if payload.get("id") == command_id:
                error = payload.get("error")
                if error:
                    raise CDPError(
                        f"CDP 命令 {method} 失败: "
                        f"{error.get('message', error)} ({error.get('code', 'unknown')})"
                    )
                return payload.get("result", {})
            if "method" in payload:
                self._events.append(payload)

    def wait_for_event(
        self,
        method: str,
        *,
        timeout: float = 20.0,
        predicate: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            for index, event in enumerate(self._events):
                if event.get("method") != method:
                    continue
                event_session = str(event.get("sessionId", "") or "")
                if self.session_id and event_session != self.session_id:
                    continue
                if not self.session_id and event_session:
                    continue
                params = event.get("params", {})
                if predicate is None or predicate(params):
                    del self._events[index]
                    return params
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CDPError(f"等待 CDP 事件 {method} 超时")
            try:
                self._ws.settimeout(remaining)
                raw = self._ws.recv()
            except WebSocketTimeoutException as exc:
                raise CDPError(f"等待 CDP 事件 {method} 超时") from exc
            except Exception as exc:
                raise CDPError(f"等待 CDP 事件 {method} 失败: {exc}") from exc
            if not raw:
                raise CDPError(f"CDP 连接已关闭，等待事件 {method} 失败")
            payload = json.loads(raw)
            if "method" in payload:
                self._events.append(payload)

    def drain_events(self, method: str | None = None) -> None:
        if method is None:
            if self.session_id:
                self._events = deque(
                    event
                    for event in self._events
                    if str(event.get("sessionId", "") or "") != self.session_id
                )
            else:
                self._events.clear()
            return
        self._events = deque(
            event
            for event in self._events
            if event.get("method") != method
            or (
                self.session_id
                and str(event.get("sessionId", "") or "") != self.session_id
            )
        )

    def evaluate(
        self,
        expression: str,
        *,
        await_promise: bool = False,
        timeout: float | None = None,
    ) -> Any:
        result = self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
            timeout=timeout,
        )
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            description = (
                details.get("exception", {}).get("description")
                or details.get("text")
                or "页面 JavaScript 执行失败"
            )
            raise CDPError(str(description))
        remote_object = result.get("result", {})
        if remote_object.get("subtype") == "error":
            raise CDPError(str(remote_object.get("description", "页面 JavaScript 错误")))
        return remote_object.get("value")

    def navigate(self, url: str, *, timeout: float = 30.0) -> str:
        self.drain_events("Page.loadEventFired")
        response = self.call("Page.navigate", {"url": url}, timeout=timeout)
        if response.get("errorText"):
            raise CDPError(f"打开页面失败: {response['errorText']}")
        try:
            self.wait_for_event("Page.loadEventFired", timeout=timeout)
        except CDPError:
            # Some client-side pages do not emit a second load event during SPA
            # navigation. The readiness check below remains authoritative.
            pass
        return str(response.get("frameId", ""))

    def wait_until(
        self,
        expression: str,
        *,
        timeout: float = 20.0,
        interval: float = 0.25,
    ) -> Any:
        deadline = time.monotonic() + timeout
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                value = self.evaluate(expression)
                if value:
                    return value
            except CDPError as exc:
                last_error = exc
            time.sleep(interval)
        detail = f": {last_error}" if last_error else ""
        raise CDPError(f"等待页面条件超时{detail}")

    def wait_document_ready(self, *, timeout: float = 20.0) -> None:
        self.wait_until(
            "document.readyState === 'complete' || document.readyState === 'interactive'",
            timeout=timeout,
        )

    def current_url(self) -> str:
        return str(self.evaluate("location.href") or "")

    def page_text(self) -> str:
        return str(self.evaluate("document.body ? document.body.innerText : ''") or "")

    def page_html(self) -> str:
        return str(self.evaluate("document.documentElement.outerHTML") or "")

    def cookies(self) -> list[dict[str, Any]]:
        result = self.call("Network.getAllCookies")
        cookies = result.get("cookies", [])
        return [item for item in cookies if isinstance(item, dict)]
