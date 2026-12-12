#!/usr/bin/env python3
"""Inspect and update pending LLM Wiki source-compilation jobs."""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any


def read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"队列文件顶层必须是对象: {path}")
    return data


def write_json(path: Path, data: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}-{uuid.uuid4().hex[:8]}.tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def queue_files(root: Path, status: str = "pending") -> list[Path]:
    base = root / ".compile-queue"
    if not base.is_dir():
        return []
    output: list[Path] = []
    for path in sorted(base.glob("*.json")):
        try:
            data = read_json(path)
        except (OSError, ValueError):
            continue
        if data.get("status", "pending") == status:
            output.append(path)
    return output


def update_source_status(root: Path, source_page: str, status: str) -> None:
    path = root / source_page
    if not path.is_file():
        raise FileNotFoundError(f"来源页不存在: {path}")
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"来源页缺少 frontmatter: {path}")
    closing = next(
        (index for index in range(1, len(lines)) if lines[index].strip() == "---"),
        None,
    )
    if closing is None:
        raise ValueError(f"来源页 frontmatter 未闭合: {path}")
    found = False
    for index in range(1, closing):
        if lines[index].startswith("compile_status:"):
            lines[index] = f"compile_status: {status}"
            found = True
            break
    if not found:
        lines.insert(closing, f"compile_status: {status}")
        closing += 1
    for index in range(1, closing):
        if lines[index].startswith("updated:"):
            lines[index] = f'updated: "{date.today().isoformat()}"'
            break
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def append_log(root: Path, action: str, title: str, detail: str) -> None:
    log_path = root / "wiki" / "log.md"
    text = log_path.read_text(encoding="utf-8").rstrip()
    entry = (
        f"\n\n## [{date.today().isoformat()}] {action} | {title}\n\n"
        f"- {detail}\n"
    )
    log_path.write_text(text + entry, encoding="utf-8")


def resolve_queue_path(root: Path, value: str) -> Path:
    candidate = Path(value).expanduser()
    if candidate.is_absolute():
        return candidate.resolve(strict=False)
    direct = (root / candidate).resolve(strict=False)
    if direct.is_file():
        return direct
    queued = (root / ".compile-queue" / candidate).resolve(strict=False)
    if queued.is_file():
        return queued
    return direct


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage LLM Wiki compile queue")
    parser.add_argument("--root", required=True, type=Path, help="Initialized Wiki root")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--next", action="store_true", help="Print the next pending job")
    action.add_argument("--complete", metavar="QUEUE_FILE", help="Mark a job completed")
    action.add_argument("--fail", metavar="QUEUE_FILE", help="Mark a job failed")
    parser.add_argument("--error", default="", help="Failure reason for --fail")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    args = parser.parse_args()

    root = args.root.expanduser().resolve(strict=False)
    if not (root / "wiki" / "index.md").is_file():
        print(f"error: not an initialized Wiki root: {root}", file=sys.stderr)
        return 2

    selected: str | None = args.complete or args.fail
    if selected is None:
        files = queue_files(root)
        payload = [
            {
                "queue": path.relative_to(root).as_posix(),
                **read_json(path),
            }
            for path in files
        ]
        if args.next:
            payload = payload[:1]
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            if not payload:
                print("没有待编译来源。")
            for item in payload:
                print(f"{item['queue']}: {item.get('title', '')}")
                print(f"  来源页: {item.get('source_page', '')}")
                if item.get("derived_path"):
                    print(f"  派生文本: {item['derived_path']}")
        return 0

    queue_path = resolve_queue_path(root, selected)
    if not queue_path.is_file():
        print(f"error: queue file not found: {queue_path}", file=sys.stderr)
        return 2
    try:
        job = read_json(queue_path)
        status = "failed" if args.fail else "done"
        job["status"] = status
        job["updated_at"] = datetime.now().astimezone().isoformat()
        if args.fail:
            job["error"] = args.error or "未提供错误信息"
        write_json(queue_path, job)
        update_source_status(root, job["source_page"], status)
        if status == "done":
            append_log(
                root,
                "compile",
                str(job.get("title", job.get("source_key", "来源"))),
                f"完成来源页编译：`{job['source_page']}`",
            )
        else:
            append_log(
                root,
                "maintain",
                str(job.get("title", job.get("source_key", "来源"))),
                f"来源页编译失败：{job.get('error')}",
            )
    except (OSError, ValueError, KeyError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    result = {"queue": str(queue_path), "status": status}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"{queue_path}: {status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
