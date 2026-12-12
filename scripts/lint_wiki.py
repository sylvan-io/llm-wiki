#!/usr/bin/env python3
"""Structural and link lint for an initialized LLM Wiki."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from urllib.parse import unquote

REQUIRED_FILES = ("AGENTS.md", "wiki/index.md", "wiki/log.md")
REQUIRED_DIRS = (
    "raw",
    "raw/assets",
    "raw/derived",
    "wiki",
    "wiki/sources",
    "wiki/entities",
    "wiki/concepts",
    "wiki/topics",
    "wiki/syntheses",
)
REQUIRED_FIELDS = (
    "title",
    "type",
    "status",
    "created",
    "updated",
    "tags",
    "sources",
)
DATE_FIELDS = ("created", "updated", "published", "retrieved")
VALID_TYPES = {"source", "entity", "concept", "topic", "synthesis"}
VALID_STATUSES = {"active", "contested", "stale"}
VALID_CONFIDENCE = {"high", "medium", "low"}

FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
WIKILINK_RE = re.compile(r"!?\[\[([^\]\n]+)\]\]")
MARKDOWN_LINK_RE = re.compile(r"(?<!!)\[[^\]\n]*\]\(([^)\n]+)\)")
FRONTMATTER_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$")
LOG_HEADING_RE = re.compile(r"^## \[(\d{4}-\d{2}-\d{2})\] ([a-z][a-z0-9-]*) \| .+$")
SOURCE_VALUE_RE = re.compile(r'"([^"]+)"|\'([^\']+)\'|([A-Za-z0-9_./-]+)')


@dataclass(frozen=True)
class Issue:
    level: str
    path: str
    message: str


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def strip_code(text: str) -> str:
    lines = text.splitlines()
    fence_char: str | None = None
    fence_len = 0
    for index, line in enumerate(lines):
        match = FENCE_RE.match(line)
        if match:
            marker = match.group(1)
            if fence_char is None:
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                fence_char = None
                fence_len = 0
            lines[index] = ""
            continue
        if fence_char is not None:
            lines[index] = ""
    without_fences = "\n".join(lines)
    return re.sub(r"`[^`\n]*`", "", without_fences)


def parse_frontmatter(text: str) -> tuple[dict[str, str] | None, str | None]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, "missing opening frontmatter delimiter"
    closing = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            closing = index
            break
    if closing is None:
        return None, "missing closing frontmatter delimiter"

    values: dict[str, str] = {}
    for line in lines[1:closing]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith((" ", "\t")):
            continue
        match = FRONTMATTER_KEY_RE.match(line)
        if match:
            values[match.group(1)] = match.group(2).strip()
    return values, None


def clean_scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def valid_date(value: str) -> bool:
    value = clean_scalar(value)
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def is_external_link(target: str) -> bool:
    lowered = target.strip().lower()
    return lowered.startswith(
        ("http://", "https://", "mailto:", "tel:", "ftp://", "data:", "#")
    )


class LinkResolver:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.keys: dict[str, set[Path]] = {}
        for base_name in ("raw", "wiki"):
            base = root / base_name
            if not base.is_dir():
                continue
            for path in base.rglob("*"):
                if path.is_file():
                    self._add_path(path)

    def _add_path(self, path: Path) -> None:
        rel = path.relative_to(self.root)
        forms = {rel.as_posix()}
        if path.suffix:
            forms.add(rel.with_suffix("").as_posix())
            forms.add(path.name)
            forms.add(path.stem)
        for form in list(forms):
            parts = Path(form).parts
            for index in range(len(parts)):
                suffix = "/".join(parts[index:])
                self.keys.setdefault(suffix.casefold(), set()).add(path)
        for form in forms:
            self.keys.setdefault(form.casefold(), set()).add(path)

    def resolve(self, target: str) -> tuple[Path | None, bool]:
        target = unquote(target.strip())
        target = target.split("#", 1)[0].strip()
        if not target or is_external_link(target):
            return None, False
        target = target.replace("\\", "/").lstrip("/")
        if target.startswith("./"):
            target = target[2:]
        candidates = self.keys.get(target.casefold(), set())
        if not candidates and target.lower().endswith(".md"):
            candidates = self.keys.get(target[:-3].casefold(), set())
        if not candidates:
            return None, False
        if len(candidates) > 1:
            return sorted(candidates, key=lambda item: item.as_posix())[0], True
        return next(iter(candidates)), False


def wikilink_targets(text: str) -> list[str]:
    targets: list[str] = []
    for raw in WIKILINK_RE.findall(strip_code(text)):
        target = raw.split("|", 1)[0].strip()
        target = target.split("#", 1)[0].strip()
        if target:
            targets.append(target)
    return targets


def markdown_targets(text: str) -> list[str]:
    targets: list[str] = []
    for raw in MARKDOWN_LINK_RE.findall(strip_code(text)):
        target = raw.strip()
        if target.startswith("<") and ">" in target:
            target = target[1 : target.index(">")]
        else:
            target = target.split(None, 1)[0]
        targets.append(target)
    return targets


def relative_markdown_target(page: Path, target: str) -> Path | None:
    target = unquote(target.strip())
    target = target.split("#", 1)[0].strip()
    if not target or is_external_link(target):
        return None
    if target.startswith("/"):
        return (page.parent / target.lstrip("/")).resolve(strict=False)
    return (page.parent / target).resolve(strict=False)


def source_ids(value: str) -> list[str]:
    value = value.strip()
    if not value or value in {"[]", "null", "~"}:
        return []
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    ids: list[str] = []
    for match in SOURCE_VALUE_RE.finditer(value):
        item = next((group for group in match.groups() if group is not None), "")
        item = item.strip()
        if item and item not in {"null", "~"}:
            ids.append(item)
    return ids


def validate_page(
    root: Path,
    page: Path,
    resolver: LinkResolver,
    issues: list[Issue],
) -> None:
    rel = page.relative_to(root).as_posix()
    text = read_text(page)
    frontmatter, error = parse_frontmatter(text)
    if error:
        issues.append(Issue("error", rel, error))
        return
    if frontmatter is None:
        issues.append(Issue("error", rel, "frontmatter could not be parsed"))
        return

    for field in REQUIRED_FIELDS:
        if field not in frontmatter:
            issues.append(Issue("error", rel, f"missing frontmatter field: {field}"))

    page_type = clean_scalar(frontmatter.get("type", ""))
    if page_type and page_type not in VALID_TYPES:
        issues.append(Issue("error", rel, f"invalid type: {page_type}"))

    status = clean_scalar(frontmatter.get("status", ""))
    if status and status not in VALID_STATUSES:
        issues.append(Issue("error", rel, f"invalid status: {status}"))

    confidence = clean_scalar(frontmatter.get("confidence", ""))
    if confidence and confidence not in VALID_CONFIDENCE:
        issues.append(Issue("error", rel, f"invalid confidence: {confidence}"))

    for field in DATE_FIELDS:
        value = frontmatter.get(field)
        if value and not valid_date(value):
            issues.append(Issue("error", rel, f"{field} must use YYYY-MM-DD"))

    if page_type == "source":
        source_path = clean_scalar(frontmatter.get("source_path", ""))
        if not source_path:
            issues.append(Issue("error", rel, "source page is missing source_path"))
        else:
            source_file = (root / source_path).resolve(strict=False)
            raw_root = (root / "raw").resolve(strict=False)
            try:
                source_file.relative_to(raw_root)
            except ValueError:
                issues.append(
                    Issue("error", rel, f"source_path must point inside raw/: {source_path}")
                )
            else:
                if not source_file.is_file():
                    issues.append(
                        Issue("error", rel, f"source_path does not exist: {source_path}")
                    )

        derived_path = clean_scalar(frontmatter.get("derived_path", ""))
        if derived_path:
            derived_file = (root / derived_path).resolve(strict=False)
            derived_root = (root / "raw" / "derived").resolve(strict=False)
            try:
                derived_file.relative_to(derived_root)
            except ValueError:
                issues.append(
                    Issue(
                        "error",
                        rel,
                        f"derived_path must point inside raw/derived/: {derived_path}",
                    )
                )
            else:
                if not derived_file.is_file():
                    issues.append(
                        Issue(
                            "error",
                            rel,
                            f"derived_path does not exist: {derived_path}",
                        )
                    )

    if status == "contested" and "争议与冲突" not in text:
        issues.append(
            Issue("warning", rel, "contested page has no '争议与冲突' section")
        )

    for source_id in source_ids(frontmatter.get("sources", "")):
        target, ambiguous = resolver.resolve(source_id)
        if ambiguous:
            issues.append(Issue("warning", rel, f"ambiguous source link: {source_id}"))
        if target is None:
            issues.append(Issue("error", rel, f"sources entry does not resolve: {source_id}"))
            continue
        target_rel = target.relative_to(root)
        if target_rel.parts[:2] != ("wiki", "sources"):
            issues.append(
                Issue("error", rel, f"sources entry is not under wiki/sources/: {source_id}")
            )
        if target.suffix.lower() != ".md":
            issues.append(Issue("error", rel, f"sources entry is not a page: {source_id}"))


def collect_issues(root: Path) -> tuple[list[Issue], int]:
    issues: list[Issue] = []

    for rel in REQUIRED_FILES:
        path = root / rel
        if not path.is_file():
            issues.append(Issue("error", rel, "required file is missing"))

    for rel in REQUIRED_DIRS:
        path = root / rel
        if not path.is_dir():
            level = "error" if rel in {"raw", "wiki"} else "warning"
            issues.append(Issue(level, rel, "required directory is missing"))

    wiki_dir = root / "wiki"
    if not wiki_dir.is_dir():
        return issues, 0

    resolver = LinkResolver(root)
    all_wiki_pages = sorted(wiki_dir.rglob("*.md"))
    content_pages = [
        page
        for page in all_wiki_pages
        if page.name not in {"index.md", "log.md"}
    ]
    content_set = set(content_pages)

    for page in content_pages:
        validate_page(root, page, resolver, issues)

    inbound: dict[Path, set[Path]] = {page: set() for page in content_pages}
    seen_wikilinks: set[tuple[Path, str]] = set()
    index_targets: set[Path] = set()

    for page in all_wiki_pages:
        rel = page.relative_to(root).as_posix()
        text = read_text(page)
        for target_text in wikilink_targets(text):
            target, ambiguous = resolver.resolve(target_text)
            if ambiguous:
                issues.append(
                    Issue("warning", rel, f"ambiguous wikilink: {target_text}")
                )
            if target is None:
                issues.append(Issue("error", rel, f"broken wikilink: {target_text}"))
                continue
            key = (page, target.as_posix())
            if key in seen_wikilinks:
                continue
            seen_wikilinks.add(key)
            if page.name == "index.md":
                index_targets.add(target)
            if page in content_set and target in inbound and target != page:
                inbound[target].add(page)

        for target_text in markdown_targets(text):
            target = relative_markdown_target(page, target_text)
            if target is None:
                continue
            try:
                target.relative_to(root)
            except ValueError:
                issues.append(Issue("error", rel, f"link escapes Wiki root: {target_text}"))
                continue
            if not target.exists():
                issues.append(Issue("error", rel, f"broken Markdown link: {target_text}"))
                continue
            if page.name == "index.md" and target in content_set:
                index_targets.add(target)
            if page in content_set and target in inbound and target != page:
                inbound[target].add(page)

    for page in content_pages:
        rel = page.relative_to(root).as_posix()
        if page not in index_targets:
            issues.append(Issue("warning", rel, "page is not linked from wiki/index.md"))
        if not inbound[page]:
            issues.append(Issue("warning", rel, "orphan page: no inbound content links"))

    log_path = root / "wiki/log.md"
    if log_path.is_file():
        entries = 0
        for line_number, line in enumerate(read_text(log_path).splitlines(), start=1):
            if not line.startswith("## "):
                continue
            entries += 1
            match = LOG_HEADING_RE.match(line)
            if not match:
                issues.append(
                    Issue(
                        "warning",
                        "wiki/log.md",
                        f"line {line_number}: heading is not in '## [YYYY-MM-DD] action | subject' format",
                    )
                )
                continue
            if not valid_date(match.group(1)):
                issues.append(
                    Issue(
                        "warning",
                        "wiki/log.md",
                        f"line {line_number}: invalid log date",
                    )
                )
        if entries == 0:
            issues.append(Issue("warning", "wiki/log.md", "log has no entries"))

    return issues, len(content_pages)


def emit_report(
    root: Path,
    issues: list[Issue],
    checked_pages: int,
    strict: bool,
    json_mode: bool,
) -> int:
    errors = [issue for issue in issues if issue.level == "error"]
    warnings = [issue for issue in issues if issue.level == "warning"]

    if json_mode:
        print(
            json.dumps(
                {
                    "root": str(root),
                    "checked_pages": checked_pages,
                    "errors": len(errors),
                    "warnings": len(warnings),
                    "issues": [asdict(issue) for issue in issues],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        for issue in errors + warnings:
            print(f"{issue.level.upper():5} {issue.path}: {issue.message}")
        print(
            f"\nSummary: {len(errors)} error(s), {len(warnings)} warning(s), "
            f"{checked_pages} content page(s) checked."
        )

    if errors:
        return 1
    if strict and warnings:
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Lint an initialized LLM Wiki for structure and link problems."
    )
    parser.add_argument(
        "--root",
        required=True,
        type=Path,
        help="Initialized Wiki root containing AGENTS.md, raw/, and wiki/.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings as failures.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON.",
    )
    args = parser.parse_args()

    root = args.root.expanduser().resolve(strict=False)
    if not root.is_dir():
        print(f"error: root is not a directory: {root}", file=sys.stderr)
        return 2

    issues, checked_pages = collect_issues(root)
    return emit_report(root, issues, checked_pages, args.strict, args.json)


if __name__ == "__main__":
    raise SystemExit(main())
