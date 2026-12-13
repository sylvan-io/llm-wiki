#!/usr/bin/env python3
"""Search LLM Wiki Markdown files with a dependency-free text matcher."""

from __future__ import annotations

import argparse
import json
import re
import sys
from functools import lru_cache
from dataclasses import asdict, dataclass
from pathlib import Path

SCOPE_DIRS = {
    "wiki": ("wiki",),
    "raw": ("raw",),
    "all": ("wiki", "raw"),
}
TEXT_SUFFIXES = {
    ".md",
    ".markdown",
    ".txt",
    ".text",
    ".rst",
    ".csv",
    ".tsv",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".toml",
    ".html",
    ".htm",
    ".xml",
    ".srt",
    ".vtt",
}
PDF_FRAGMENT_DIRS = {"chapters", "pages", "tables"}


@dataclass
class Match:
    path: str
    line: int
    text: str
    score: int


def terms_for(query: str) -> list[str]:
    return [term.casefold() for term in re.findall(r"\S+", query) if term]


def _pdf_extraction_parts(path: Path) -> tuple[Path, Path, Path] | None:
    parts = path.parts
    if "extractions" not in parts:
        return None
    index = parts.index("extractions")
    if index == 0:
        return None
    capture_dir = Path(*parts[:index])
    extraction_dir = Path(*parts[: index + 2])
    try:
        relative = path.relative_to(extraction_dir)
    except ValueError:
        return None
    return capture_dir, extraction_dir, relative


@lru_cache(maxsize=None)
def _current_pdf_extraction(capture_dir: Path) -> Path | None:
    latest = capture_dir / "latest.json"
    if latest.is_file():
        try:
            data = json.loads(latest.read_text(encoding="utf-8"))
            value = str(data.get("extraction_path") or "").strip()
            if value:
                candidate = (capture_dir / value).resolve(strict=False)
                if candidate.is_dir():
                    return candidate
            content = str(data.get("content_path") or "").strip()
            if content:
                candidate = Path(content).expanduser()
                if not candidate.is_absolute():
                    candidate = capture_dir / candidate
                candidate = candidate.resolve(strict=False)
                if candidate.parent.is_dir():
                    return candidate.parent
        except (OSError, ValueError, TypeError):
            pass
    manifests = sorted(
        (capture_dir / "extractions").glob("*/manifest.json"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )
    return manifests[0].parent if manifests else None


def should_search_pdf_path(path: Path, *, include_fragments: bool) -> bool:
    """Return whether a path under a PDF extraction should be searched."""

    parts = path.parts
    if (
        "documents" in parts
        and "pdf" in parts
        and path.name in {"metadata.json", "bundle.json"}
    ):
        return False
    if path.name == "latest.json" and (path.parent / "extractions").is_dir():
        return False
    parsed = _pdf_extraction_parts(path)
    if parsed is None:
        return True
    capture_dir, extraction_dir, relative = parsed
    current = _current_pdf_extraction(capture_dir)
    if current is not None:
        try:
            extraction_dir.resolve(strict=False).relative_to(current.resolve(strict=False))
        except ValueError:
            return False
    if relative.as_posix() == "content.md":
        return True
    if include_fragments and relative.parts and relative.parts[0] in PDF_FRAGMENT_DIRS:
        return True
    return False


def searchable_files(
    root: Path,
    scope: str,
    *,
    include_fragments: bool = False,
) -> list[Path]:
    files: list[Path] = []
    for directory in SCOPE_DIRS[scope]:
        base = root / directory
        if not base.is_dir():
            continue
        files.extend(
            path
            for path in base.rglob("*")
            if path.is_file()
            and path.suffix.lower() in TEXT_SUFFIXES
            and not any(part.startswith(".") for part in path.relative_to(root).parts)
            and should_search_pdf_path(path, include_fragments=include_fragments)
        )
    return sorted(set(files))


def line_score(line: str, query: str, terms: list[str]) -> int:
    haystack = line.casefold()
    score = 0
    if query and query in haystack:
        score += 100
    score += sum(20 for term in terms if term in haystack)
    if line.lstrip().startswith("#"):
        score += 5
    return score


def search_file(
    root: Path, path: Path, query: str, terms: list[str], all_lines: bool
) -> list[Match]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    rel = path.relative_to(root).as_posix()
    content = "\n".join(lines).casefold()
    matched_terms = [term for term in terms if term in content]
    if terms and not matched_terms:
        return []

    filename_score = 30 if any(term in path.stem.casefold() for term in terms) else 0
    phrase_score = 100 if query and query in content else 0
    term_score = 15 * len(matched_terms)

    scored_lines = [
        (index, line, line_score(line, query, terms))
        for index, line in enumerate(lines, start=1)
    ]
    local_matches = [(index, line, score) for index, line, score in scored_lines if score]
    if not local_matches:
        return []

    local_matches.sort(key=lambda item: (-item[2], item[0]))
    selected = local_matches if all_lines else local_matches[:1]
    base_score = filename_score + phrase_score + term_score
    return [
        Match(path=rel, line=index, text=line.strip()[:300], score=base_score + score)
        for index, line, score in selected
    ]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Search Wiki Markdown, raw text sources, and raw/derived text "
            "using plain text matching."
        )
    )
    parser.add_argument("query", nargs="+", help="Search terms or phrase")
    parser.add_argument(
        "--root",
        required=True,
        type=Path,
        help="Initialized Wiki root containing raw/ and wiki/.",
    )
    parser.add_argument(
        "--scope",
        choices=sorted(SCOPE_DIRS),
        default="wiki",
        help=(
            "Search only the wiki, raw text/derived sources, or both. "
            "Binary originals are not parsed directly. Default: wiki."
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=30,
        help="Maximum number of matching files or lines. Default: 30.",
    )
    parser.add_argument(
        "--all-lines",
        action="store_true",
        help="Show every matching line instead of one best line per file.",
    )
    parser.add_argument(
        "--include-fragments",
        action="store_true",
        help=(
            "Also search chapters/, pages/, and tables/ in the current PDF "
            "extraction selected by latest.json. Default: false."
        ),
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
    if args.limit < 1:
        print("error: --limit must be at least 1", file=sys.stderr)
        return 2

    raw_query = " ".join(args.query).strip()
    query = raw_query.casefold()
    terms = terms_for(raw_query)
    if not terms:
        print("error: query cannot be empty", file=sys.stderr)
        return 2

    files = searchable_files(
        root,
        args.scope,
        include_fragments=args.include_fragments,
    )
    if not files:
        print(
            f"error: no searchable text files found under scope '{args.scope}' in {root}",
            file=sys.stderr,
        )
        return 2

    matches: list[Match] = []
    for path in files:
        matches.extend(search_file(root, path, query, terms, args.all_lines))

    matches.sort(key=lambda match: (-match.score, match.path, match.line))
    matches = matches[: args.limit]

    if args.json:
        print(
            json.dumps(
                {"query": raw_query, "scope": args.scope, "matches": [asdict(m) for m in matches]},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if not matches:
        print(f"No matches for {raw_query!r} in scope '{args.scope}'.")
        return 0

    print(f"Found {len(matches)} match(es) for {raw_query!r}:")
    for match in matches:
        print(f"\n{match.path}:{match.line}  score={match.score}")
        print(f"  {match.text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
