#!/usr/bin/env python3
"""Initialize an LLM Wiki from the bundled template."""

from __future__ import annotations

import argparse
import shutil
import sys
from datetime import date
from pathlib import Path

TEXT_SUFFIXES = {
    ".md",
    ".markdown",
    ".txt",
    ".yaml",
    ".yml",
    ".json",
    ".toml",
    ".csv",
}

RUNTIME_DIRS = (
    ".inbox/crawler",
    ".inbox/pdf",
    ".compile-queue",
    "raw/documents/pdf",
)


def parse_date(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "date must use YYYY-MM-DD and be a valid calendar date"
        ) from exc
    if parsed.isoformat() != value:
        raise argparse.ArgumentTypeError("date must use YYYY-MM-DD")
    return value


def load_replacements(root: Path, title: str, day: str) -> dict[str, str]:
    return {
        "{{WIKI_TITLE}}": title,
        "{{ROOT_NAME}}": root.name or "wiki",
        "{{DATE}}": day,
    }


def template_files(template_root: Path) -> list[Path]:
    return sorted(path for path in template_root.rglob("*") if path.is_file())


def target_path_for(root: Path, template_root: Path, source: Path) -> Path:
    return root / source.relative_to(template_root)


def preflight(root: Path, template_root: Path) -> list[Path]:
    conflicts: list[Path] = []
    for source in template_files(template_root):
        target = target_path_for(root, template_root, source)
        if target.exists():
            conflicts.append(target)
        for parent in target.parents:
            if parent == root:
                break
            if parent.exists() and not parent.is_dir():
                conflicts.append(parent)
    return sorted(set(conflicts))


def render_text(source: Path, replacements: dict[str, str]) -> str:
    text = source.read_text(encoding="utf-8")
    for placeholder, value in replacements.items():
        text = text.replace(placeholder, value)
    return text


def initialize(root: Path, title: str, day: str, dry_run: bool) -> int:
    skill_root = Path(__file__).resolve().parent.parent
    template_root = skill_root / "assets" / "wiki-template"
    if not template_root.is_dir():
        print(f"error: bundled template not found: {template_root}", file=sys.stderr)
        return 2

    root = root.expanduser().resolve(strict=False)
    if root == skill_root:
        print(
            "error: refusing to initialize the Wiki inside the Skill source directory",
            file=sys.stderr,
        )
        return 1
    conflicts = preflight(root, template_root)
    if conflicts:
        print("error: refusing to overwrite existing paths:", file=sys.stderr)
        for conflict in conflicts:
            print(f"  - {conflict}", file=sys.stderr)
        return 1

    files = template_files(template_root)
    replacements = load_replacements(root, title, day)

    if dry_run:
        print(f"Would initialize LLM Wiki at {root}")
        for source in files:
            target = target_path_for(root, template_root, source)
            print(f"  + {target}")
        return 0

    try:
        root.mkdir(parents=True, exist_ok=True)
        for runtime_dir in RUNTIME_DIRS:
            (root / runtime_dir).mkdir(parents=True, exist_ok=True)
        for source in files:
            target = target_path_for(root, template_root, source)
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.suffix.lower() in TEXT_SUFFIXES or source.name.startswith("."):
                with target.open("w", encoding="utf-8", newline="\n") as handle:
                    handle.write(render_text(source, replacements))
            else:
                shutil.copy2(source, target)
    except OSError as exc:
        print(f"error: initialization failed: {exc}", file=sys.stderr)
        return 1

    print(f"Initialized LLM Wiki at {root}")
    print(f"Created {len(files)} files from {template_root}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Initialize an LLM Wiki in a target project."
    )
    parser.add_argument(
        "--root",
        required=True,
        type=Path,
        help="Target project root. The raw/ and wiki/ directories are created here.",
    )
    parser.add_argument(
        "--title",
        default=None,
        help="Human-readable Wiki title. Defaults to the target directory name.",
    )
    parser.add_argument(
        "--date",
        default=date.today().isoformat(),
        type=parse_date,
        help="Initialization date in YYYY-MM-DD format. Defaults to today.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show files that would be created without writing anything.",
    )
    args = parser.parse_args()

    root = args.root
    title = args.title or root.expanduser().resolve(strict=False).name or "LLM Wiki"
    if "\n" in title or "\r" in title:
        print("error: --title must be a single line", file=sys.stderr)
        return 2
    return initialize(root, title, args.date, args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
