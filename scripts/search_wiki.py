#!/usr/bin/env python3
"""Search LLM Wiki Markdown files with a dependency-free text matcher."""

from __future__ import annotations

import argparse
import json
import re
import sys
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


@dataclass
class Match:
    path: str
    line: int
    text: str
    score: int


def terms_for(query: str) -> list[str]:
    return [term.casefold() for term in re.findall(r"\S+", query) if term]


def searchable_files(root: Path, scope: str) -> list[Path]:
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

    files = searchable_files(root, args.scope)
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
